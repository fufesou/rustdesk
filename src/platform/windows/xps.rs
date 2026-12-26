use hbb_common::{anyhow::anyhow, bail, ResultType};
use windows::{
    core::{w, BOOL, HSTRING},
    Win32::{
        Foundation::RPC_E_CHANGED_MODE,
        Graphics::Gdi::{
            CreateICW, DeleteDC, GetDeviceCaps, DEVMODEW, DEVMODEW_0, DEVMODEW_0_0,
            DMORIENT_LANDSCAPE, DMORIENT_PORTRAIT, DM_ORIENTATION, DM_PAPERLENGTH, DM_PAPERWIDTH,
            DM_SPECVERSION, HORZRES, LOGPIXELSX, LOGPIXELSY, PHYSICALHEIGHT, PHYSICALOFFSETX,
            PHYSICALOFFSETY, PHYSICALWIDTH, VERTRES,
        },
        Storage::Xps::{
            IXpsOMGeometry, IXpsOMObjectFactory, IXpsOMPackage, IXpsOMPage, XpsOMObjectFactory,
            XPS_MATRIX, XPS_POINT, XPS_RECT, XPS_SEGMENT_TYPE_LINE, XPS_SIZE,
        },
        System::Com,
        UI::Shell::SHCreateMemStream,
    },
};

const XPS_UNITS_PER_INCH: f32 = 96.0;
const TENTHS_MM_PER_INCH: f32 = 254.0;

struct Apartment;

impl Drop for Apartment {
    fn drop(&mut self) {
        unsafe { Com::CoUninitialize() };
    }
}

pub(super) fn prepare(name: &str, data: Vec<u8>, fit: bool) -> ResultType<Vec<u8>> {
    if !fit {
        return Ok(data);
    }
    let hr = unsafe { Com::CoInitializeEx(None, Com::COINIT_MULTITHREADED) };
    let _apartment = if hr == RPC_E_CHANGED_MODE {
        None
    } else {
        hr.ok()?;
        Some(Apartment)
    };
    let factory: IXpsOMObjectFactory =
        unsafe { Com::CoCreateInstance(&XpsOMObjectFactory, None, Com::CLSCTX_INPROC_SERVER) }?;
    u32::try_from(data.len())?;
    let stream = unsafe { SHCreateMemStream(Some(&data)) }
        .ok_or_else(|| anyhow!("Failed to open the XPS print job"))?;
    let package = unsafe { factory.CreatePackageFromStream(&stream, false) }?;
    let documents = unsafe { package.GetDocumentSequence()?.GetDocuments() }?;
    let printer = HSTRING::from(name);
    let mut changed = false;
    for index in 0..unsafe { documents.GetCount() }? {
        let pages = unsafe { documents.GetAt(index)?.GetPageReferences() }?;
        for i in 0..unsafe { pages.GetCount() }? {
            let page = unsafe { pages.GetAt(i)?.GetPage() }?;
            changed |= fit_page(&factory, &page, &printer)?;
        }
    }
    if !changed {
        return Ok(data);
    }
    drop(data);
    write_package(&package)
}

fn paper_length(units: f32) -> ResultType<i16> {
    let length = (units * TENTHS_MM_PER_INCH / XPS_UNITS_PER_INCH).round();
    if !(1.0..=i16::MAX as f32).contains(&length) {
        bail!("Invalid XPS paper dimension: {units}");
    }
    Ok(length as i16)
}

fn printable_area(printer: &HSTRING, page: XPS_SIZE) -> ResultType<XPS_RECT> {
    let width = paper_length(page.width)?;
    let height = paper_length(page.height)?;
    let orientation = if width > height {
        DMORIENT_LANDSCAPE
    } else {
        DMORIENT_PORTRAIT
    };
    // The queue default can be Letter even when the XPS job requests A4.
    let mode = DEVMODEW {
        dmSize: std::mem::size_of::<DEVMODEW>() as u16,
        dmSpecVersion: DM_SPECVERSION.0 as u16,
        dmFields: DM_ORIENTATION | DM_PAPERWIDTH | DM_PAPERLENGTH,
        Anonymous1: DEVMODEW_0 {
            Anonymous1: DEVMODEW_0_0 {
                dmOrientation: orientation as i16,
                dmPaperWidth: width.min(height),
                dmPaperLength: width.max(height),
                ..Default::default()
            },
        },
        ..Default::default()
    };
    let dc = unsafe { CreateICW(w!("WINSPOOL"), printer, None, Some(&mode)) };
    if dc.is_invalid() {
        bail!(
            "Failed to query printer settings: {}",
            std::io::Error::last_os_error()
        );
    }
    let cap = |index| unsafe { GetDeviceCaps(Some(dc), index) };
    let horizontal = [PHYSICALWIDTH, PHYSICALOFFSETX, HORZRES, LOGPIXELSX].map(cap);
    let vertical = [PHYSICALHEIGHT, PHYSICALOFFSETY, VERTRES, LOGPIXELSY].map(cap);
    unsafe { DeleteDC(dc) }.ok()?;
    let (x, width) = printable_axis(page.width, horizontal)?;
    let (y, height) = printable_axis(page.height, vertical)?;
    Ok(XPS_RECT {
        x,
        y,
        width,
        height,
    })
}

fn printable_axis(extent: f32, caps: [i32; 4]) -> ResultType<(f32, f32)> {
    let [physical, offset, printable, dpi] = caps;
    if physical <= 0 || printable <= 0 || dpi <= 0 {
        bail!("Invalid printer dimensions: {caps:?}");
    }
    let pixel = XPS_UNITS_PER_INCH / dpi as f32;
    // DEVMODE rounds to tenths of a millimeter and GDI reports whole pixels.
    let precision = XPS_UNITS_PER_INCH / TENTHS_MM_PER_INCH + pixel;
    if (physical as f32 * pixel - extent).abs() > precision {
        bail!("The printer did not accept the XPS paper size");
    }
    let start = offset.max(0) as f32 * pixel;
    let end = (physical as f32 - printable as f32 - offset as f32).max(0.0) * pixel;
    if start + end >= extent {
        bail!("The printer has no printable area");
    }
    Ok((start, extent - start - end))
}

fn fit_matrix(page: XPS_SIZE, area: XPS_RECT) -> Option<XPS_MATRIX> {
    let scale = (area.width / page.width).min(area.height / page.height);
    if scale >= 1.0 {
        return None;
    }
    Some(XPS_MATRIX {
        m11: scale,
        m22: scale,
        m31: area.x + (area.width - page.width * scale) / 2.0,
        m32: area.y + (area.height - page.height * scale) / 2.0,
        ..Default::default()
    })
}

fn page_clip(factory: &IXpsOMObjectFactory, size: XPS_SIZE) -> ResultType<IXpsOMGeometry> {
    // Closing the figure supplies the fourth edge.
    const OPEN_EDGES: usize = 3;
    let points = [size.width, 0.0, size.width, size.height, 0.0, size.height];
    unsafe {
        let figure = factory.CreateGeometryFigure(&XPS_POINT::default())?;
        figure.SetSegments(
            OPEN_EDGES as u32,
            points.len() as u32,
            [XPS_SEGMENT_TYPE_LINE; OPEN_EDGES].as_ptr(),
            points.as_ptr(),
            [BOOL::default(); OPEN_EDGES].as_ptr(),
        )?;
        figure.SetIsClosed(true)?;
        figure.SetIsFilled(true)?;
        let clip = factory.CreateGeometry()?;
        clip.GetFigures()?.Append(&figure)?;
        Ok(clip)
    }
}

fn fit_page(
    factory: &IXpsOMObjectFactory,
    page: &IXpsOMPage,
    printer: &HSTRING,
) -> ResultType<bool> {
    let size = unsafe { page.GetPageDimensions() }?;
    let Some(matrix) = fit_matrix(size, printable_area(printer, size)?) else {
        return Ok(false);
    };
    unsafe {
        let canvas = factory.CreateCanvas()?;
        // Preserve the implicit FixedPage clip when its visuals move inward.
        canvas.SetClipGeometryLocal(&page_clip(factory, size)?)?;
        canvas.SetTransformLocal(&factory.CreateMatrixTransform(&matrix)?)?;
        let children = canvas.GetVisuals()?;
        let visuals = page.GetVisuals()?;
        // Detach from the end to avoid repeatedly shifting a large page's visuals.
        let mut items = Vec::new();
        for index in (0..visuals.GetCount()?).rev() {
            items.push(visuals.GetAt(index)?);
            visuals.RemoveAt(index)?;
        }
        for item in items.iter().rev() {
            children.Append(item)?;
        }
        visuals.Append(&canvas)?;
    }
    Ok(true)
}

fn write_package(package: &IXpsOMPackage) -> ResultType<Vec<u8>> {
    let stream = unsafe { SHCreateMemStream(None) }
        .ok_or_else(|| anyhow!("Failed to create the fitted XPS stream"))?;
    let mut size = 0;
    let mut read = 0;
    unsafe {
        package.WriteToStream(&stream, false)?;
        stream.Seek(0, Com::STREAM_SEEK_END, Some(&mut size))?;
        stream.Seek(0, Com::STREAM_SEEK_SET, None)?;
    }
    let size = u32::try_from(size)?;
    let mut data = vec![0; size as usize];
    unsafe { stream.Read(data.as_mut_ptr().cast(), size, Some(&mut read)) }.ok()?;
    if read != size {
        bail!("Failed to read the complete fitted XPS job");
    }
    Ok(data)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a4_edge_marks_fit_inside_the_printable_area() {
        let page = XPS_SIZE {
            width: 210.0,
            height: 297.0,
        };
        let printable = XPS_RECT {
            x: 4.1,
            y: 4.1,
            width: 201.8,
            height: 288.8,
        };
        let fit = fit_matrix(page, printable).unwrap();
        assert_eq!(fit.m11, fit.m22);
        for (offset, last, end) in [(fit.m31, 209.5, 205.9), (fit.m32, 296.5, 292.9)] {
            assert!(0.5 * fit.m11 + offset >= 4.1);
            assert!(last * fit.m11 + offset <= end);
        }
    }

    #[test]
    fn landscape_centers_between_unequal_hardware_margins() {
        let page = XPS_SIZE {
            width: 1122.56,
            height: 793.76,
        };
        let (x, width) = printable_axis(page.width, [7016, 70, 6646, 600]).unwrap();
        let (y, height) = printable_axis(page.height, [4961, 70, 4821, 600]).unwrap();
        let area = XPS_RECT {
            x,
            y,
            width,
            height,
        };
        let fit = fit_matrix(page, area).unwrap();
        let pixel = XPS_UNITS_PER_INCH / 600.0;
        let right = page.width - fit.m31 - fit.m11 * page.width;
        let bottom = page.height - fit.m32 - fit.m22 * page.height;
        assert!((fit.m31 - 70.0 * pixel).abs() < pixel);
        assert!((right - 300.0 * pixel).abs() < pixel);
        assert!((fit.m32 - bottom).abs() < pixel);
    }

    #[test]
    fn borderless_output_keeps_the_original_page() {
        let page = XPS_SIZE {
            width: 793.76,
            height: 1122.56,
        };
        let (x, width) = printable_axis(page.width, [4961, 0, 4961, 600]).unwrap();
        let (y, height) = printable_axis(page.height, [7016, 0, 7016, 600]).unwrap();
        let printable = XPS_RECT {
            x,
            y,
            width,
            height,
        };
        assert!(fit_matrix(page, printable).is_none());
    }
}
