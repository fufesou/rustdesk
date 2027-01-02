//! E2E-only checks. Run the test binary from the dedicated sample folder.
#![cfg(windows)]

use base::{
    file_drop::Offer,
    message_proto::{FileDropRead, FileType},
};
use std::{env, fs, os::windows::fs::MetadataExt, path::PathBuf};
use winapi::um::winnt::{
    FILE_ATTRIBUTE_OFFLINE, FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS, FILE_ATTRIBUTE_REPARSE_POINT,
};

const SAMPLES: [&str; 2] = ["local.txt", "online.txt"];
const REPETITIONS: usize = 4096;
const BLOCK: u32 = 4096;

fn root() -> PathBuf {
    let dir = env::current_dir().unwrap();
    assert!(dir
        .file_name()
        .unwrap()
        .to_str()
        .unwrap()
        .starts_with("rd-drop-test-"));
    dir
}

fn verify(paths: Vec<PathBuf>, names: &[&str]) {
    let paths = paths
        .iter()
        .map(|p| p.to_str().unwrap().to_owned())
        .collect();
    let (mut offer, start) = Offer::prepare(paths, 0, 0).unwrap();
    let mut remaining = names.to_vec();
    for (index, item) in start.files.iter().enumerate() {
        if item.entry_type.enum_value() != Ok(FileType::File) {
            continue;
        }
        let name = item.name.rsplit('\\').next().unwrap();
        let position = remaining.iter().position(|&n| n == name).unwrap();
        remaining.remove(position);
        let bytes = format!("{name}|0123456789\n").repeat(REPETITIONS);
        assert_eq!(item.size, bytes.len() as u64);
        for offset in (0..bytes.len()).step_by(BLOCK as usize) {
            let block = offer
                .read(&FileDropRead {
                    index: index as u32,
                    offset: offset as u64,
                    length: BLOCK,
                    ..Default::default()
                })
                .unwrap();
            assert_eq!(
                block.as_ref(),
                &bytes.as_bytes()[offset..offset + BLOCK as usize]
            );
        }
        println!("Matched {} bytes of {name}", bytes.len());
    }
    assert!(remaining.is_empty());
}

fn sample(index: usize) -> PathBuf {
    let file = root().join(SAMPLES[index]);
    let flags = fs::symlink_metadata(&file).unwrap().file_attributes();
    println!("Sample {index}, attributes {flags:#x}");
    let remote = FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS;
    assert_eq!(flags & remote != 0, index == 1);
    file
}

#[test]
#[ignore = "requires a hydrated cloud file"]
fn downloaded() {
    verify(vec![sample(0)], &SAMPLES[..1]);
}

#[test]
#[ignore = "requires an online-only cloud file"]
fn online_only() {
    verify(vec![sample(1)], &SAMPLES[1..]);
}

#[test]
#[ignore = "requires two cloud files with different availability"]
fn mixed_selection() {
    verify(vec![sample(0), sample(1)], &SAMPLES);
}

#[test]
#[ignore = "requires a cloud folder containing just the two samples"]
fn mixed_folder() {
    sample(0);
    sample(1);
    verify(vec![root()], &SAMPLES);
}

// Windows may hide the reparse and offline bits for compatibility. Exercise
// the exposed case in a separate test process, without changing the machine.
fn expose_placeholders() {
    #[link(name = "ntdll")]
    extern "system" {
        fn RtlSetProcessPlaceholderCompatibilityMode(mode: i8) -> i8;
    }
    const PHCM_EXPOSE_PLACEHOLDERS: i8 = 2;
    let previous = unsafe { RtlSetProcessPlaceholderCompatibilityMode(PHCM_EXPOSE_PLACEHOLDERS) };
    assert!(previous >= 0);
}

#[test]
#[ignore = "requires the isolated Cloud Files provider"]
fn exposed_selection() {
    expose_placeholders();
    let files = vec![sample(0), sample(1)];
    for file in &files {
        let flags = fs::symlink_metadata(file).unwrap().file_attributes();
        assert_ne!(flags & FILE_ATTRIBUTE_REPARSE_POINT, 0);
    }
    verify(files, &SAMPLES);
}

#[test]
#[ignore = "requires the isolated Cloud Files provider"]
fn exposed_folder() {
    expose_placeholders();
    let flags = fs::symlink_metadata(root()).unwrap().file_attributes();
    assert_ne!(flags & FILE_ATTRIBUTE_REPARSE_POINT, 0);
    mixed_folder();
}

#[test]
#[ignore = "requires a disposable desktop with symlinks and a junction"]
fn links() {
    for name in ["file-link", "directory-link", "junction"] {
        let path = root().join(name);
        let metadata = fs::symlink_metadata(&path).unwrap();
        assert!(metadata.is_symlink());
        assert!(Offer::prepare(vec![path.to_str().unwrap().to_owned()], 0, 0).is_err());
        println!("Rejected {name}");
    }
}
