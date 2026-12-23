// Included only in a disposable Windows measurement build of 1.4.9.
use std::{cell::Cell, fs::OpenOptions, io::Write, time::Duration};

const FINAL: (i32, i32) = (600, 472);
const HOVER: i32 = 0;
const DRAG: i32 = 8;
const UP: i32 = 10;

thread_local! {
    static TIMINGS: Cell<Option<(u64, u64)>> = const { Cell::new(None) };
}

pub fn stages(desktop: Duration, movement: Duration) {
    TIMINGS.with(|t| t.set(Some((nanos(desktop), nanos(movement)))));
}

fn nanos(time: Duration) -> u64 {
    time.as_nanos() as u64
}

#[derive(Default)]
pub struct Cost {
    moves: u64,
    missing: u64,
    desktop: u64,
    movement: u64,
    service: u64,
    max_wait: u64,
    tail_wait: u64,
}

impl Cost {
    pub fn record(
        &mut self,
        packet: (i32, i32, i32),
        wait: Duration,
        service: Duration,
    ) -> Option<Self> {
        let (mask, x, y) = packet;
        self.max_wait = self.max_wait.max(nanos(wait));
        if matches!(mask, HOVER | DRAG) {
            self.moves += 1;
            self.service += nanos(service);
            if let Some((desk, movement)) = TIMINGS.with(Cell::take) {
                self.desktop += desk;
                self.movement += movement;
            } else {
                self.missing += 1;
            }
        }
        if mask == UP || (mask == HOVER && (x, y) == FINAL) {
            self.tail_wait = nanos(wait);
            return Some(std::mem::take(self));
        }
        None
    }

    // No disk I/O until the final move or release has been dispatched.
    pub fn write(&self) -> std::io::Result<()> {
        let path = std::env::temp_dir().join("motion-cost.csv");
        let mut out = OpenOptions::new().create(true).append(true).open(path)?;
        writeln!(
            out,
            "{},{},{},{},{},{},{}",
            self.moves,
            self.missing,
            self.desktop,
            self.movement,
            self.service,
            self.max_wait,
            self.tail_wait
        )
    }
}
