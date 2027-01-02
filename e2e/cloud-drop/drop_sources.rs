//! E2E-only checks. Run the test binary from the dedicated sample folder.
#![cfg(windows)]

use base::{
    file_drop::Offer,
    message_proto::{FileDropRead, FileType},
};
use std::{env, fs, os::windows::fs::MetadataExt, path::PathBuf};
use winapi::um::winnt::{FILE_ATTRIBUTE_OFFLINE, FILE_ATTRIBUTE_REPARSE_POINT};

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
    assert_ne!(flags & FILE_ATTRIBUTE_REPARSE_POINT, 0);
    assert_eq!(flags & FILE_ATTRIBUTE_OFFLINE != 0, index == 1);
    file
}

#[test]
#[ignore = "requires a hydrated OneDrive test file"]
fn downloaded() {
    verify(vec![sample(0)], &SAMPLES[..1]);
}

#[test]
#[ignore = "requires an online-only OneDrive test file"]
fn online_only() {
    verify(vec![sample(1)], &SAMPLES[1..]);
}

#[test]
#[ignore = "requires two OneDrive samples with different availability"]
fn mixed_selection() {
    verify(vec![sample(0), sample(1)], &SAMPLES);
}

#[test]
#[ignore = "requires an isolated OneDrive folder containing just the two samples"]
fn mixed_folder() {
    sample(0);
    sample(1);
    verify(vec![root()], &SAMPLES);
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
