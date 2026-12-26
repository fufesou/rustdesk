use hbb_common::{anyhow::anyhow, bail, ResultType};
use std::collections::{hash_map::Entry, HashMap};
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
const TENTHS_PER_MM: f32 = 10.0;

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
    let mut areas = HashMap::new();
    let mut page_number = 0;
    let mut changed = false;
    for index in 0..unsafe { documents.GetCount() }? {
        let pages = unsafe { documents.GetAt(index)?.GetPageReferences() }?;
        for i in 0..unsafe { pages.GetCount() }? {
            let page = unsafe { pages.GetAt(i)?.GetPage() }?;
            page_number += 1;
            let size = unsafe { page.GetPageDimensions() }?;
            let key = (size.width.to_bits(), size.height.to_bits());
            let area = match areas.entry(key) {
                Entry::Occupied(entry) => *entry.get(),
                Entry::Vacant(entry) => *entry.insert(printable_area(&printer, size, page_number)?),
            };
            if let Some(matrix) = fit_matrix(size, area) {
                transform_page(&factory, &page, &matrix)?;
                changed = true;
            }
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

fn printable_area(printer: &HSTRING, page: XPS_SIZE, number: u32) -> ResultType<XPS_RECT> {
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
    area_from_caps(page, horizontal, vertical).map_err(|e| {
        anyhow!(
            "Page {number} ({:.1} × {:.1} mm): {e}",
            width as f32 / TENTHS_PER_MM,
            height as f32 / TENTHS_PER_MM
        )
    })
}

fn area_from_caps(
    page: XPS_SIZE,
    horizontal: [i32; 4],
    vertical: [i32; 4],
) -> ResultType<XPS_RECT> {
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
    if offset == 0 && printable == physical {
        return Ok((0.0, extent));
    }
    let start = offset.max(0) as f32 * pixel;
    let end = ((offset as f32 + printable as f32) * pixel).min(extent);
    if start >= end {
        bail!("The printer has no printable area");
    }
    Ok((start, end - start))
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

fn transform_page(
    factory: &IXpsOMObjectFactory,
    page: &IXpsOMPage,
    matrix: &XPS_MATRIX,
) -> ResultType<()> {
    unsafe {
        let canvas = factory.CreateCanvas()?;
        // Preserve the implicit FixedPage clip when its visuals move inward.
        canvas.SetClipGeometryLocal(&page_clip(factory, page.GetPageDimensions()?)?)?;
        canvas.SetTransformLocal(&factory.CreateMatrixTransform(matrix)?)?;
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
    Ok(())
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
            width: 793.76,
            height: 1122.56,
        };
        let area = area_from_caps(page, [2480, 150, 2180, 300], [3508, 150, 3207, 300]).unwrap();
        let fit = fit_matrix(page, area).unwrap();
        let pixel = XPS_UNITS_PER_INCH / 300.0;
        assert_eq!(fit.m11, fit.m22);
        assert!(fit.m31 >= 150.0 * pixel && fit.m32 >= 150.0 * pixel);
        assert!(fit.m31 + page.width * fit.m11 <= 2330.0 * pixel);
        assert!(fit.m32 + page.height * fit.m22 <= 3357.0 * pixel);
    }

    #[test]
    fn landscape_centers_between_unequal_hardware_margins() {
        let page = XPS_SIZE {
            width: 1122.56,
            height: 793.76,
        };
        let area = area_from_caps(page, [7016, 70, 6646, 600], [4961, 70, 4821, 600]).unwrap();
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
        let printable = area_from_caps(page, [2480, 0, 2480, 300], [3508, 0, 3508, 300]).unwrap();
        assert!(fit_matrix(page, printable).is_none());
    }
}
