use crate::input::{MOUSE_BUTTON_LEFT, MOUSE_TYPE_DOWN, MOUSE_TYPE_UP};
use base::message_proto::{ControlKey, KeyEvent, KeyboardMode};
use std::time::{SystemTime, UNIX_EPOCH};

const REFUSALS: usize = 3;
const BUTTON_SHIFT: u32 = 3;
const STEP: i32 = 10;

fn now_micros() -> ResultType<u128> {
    Ok(SystemTime::now().duration_since(UNIX_EPOCH)?.as_micros())
}

async fn tap(session: &mut Session, key: ControlKey) -> ResultType<()> {
    let mut event = KeyEvent::new();
    event.mode = KeyboardMode::Legacy.into();
    event.press = true;
    event.set_control_key(key);
    let mut msg = Message::new();
    msg.set_key_event(event);
    session.peer.send(&msg).await?;
    Ok(())
}

async fn click(session: &mut Session, point: (i32, i32)) -> ResultType<()> {
    session.hover(point).await?;
    for action in [MOUSE_TYPE_DOWN, MOUSE_TYPE_UP] {
        let mut msg = Message::new();
        msg.set_mouse_event(MouseEvent {
            mask: action | (MOUSE_BUTTON_LEFT << BUTTON_SHIFT),
            ..Default::default()
        });
        session.peer.send(&msg).await?;
    }
    Ok(())
}

async fn exercise_input(session: &mut Session, trial: usize) -> ResultType<()> {
    let started = now_micros()?;
    tap(session, ControlKey::F7).await?;
    click(session, (HOVER.0 + i32::try_from(trial)? * STEP, HOVER.1)).await?;
    tap(session, ControlKey::F8).await?;
    println!("Sent input {started} {}", now_micros()?);
    Ok(())
}

#[tokio::test]
async fn refused_input_timing() -> ResultType<()> {
    ensure!(env::var("GITHUB_ACTIONS")? == "true");
    let home = env::var("HOME")?;
    let root = Path::new(&home);
    ensure!(root.starts_with(env::var("RUNNER_TEMP")?));
    let path = root.join("rejected.txt");
    fs::write(&path, b"not copied")?;
    let mut session = login().await?;
    let mut input = tokio::io::BufReader::new(tokio::io::stdin()).lines();
    ensure!(input.next_line().await?.as_deref() == Some("focus"));
    click(&mut session, POINT).await?;
    for trial in 0..REFUSALS + 2 {
        ensure!(input.next_line().await?.as_deref() == Some("ready"));
        ensure!(!mounted()?);
        if trial == 0 || trial == REFUSALS + 1 {
            exercise_input(&mut session, trial).await?;
            continue;
        }
        let start = now_micros()?;
        let _offer = session.start(&path, POINT).await?;
        // Wait until the native target actually sees the Wayland drag.
        ensure!(input.next_line().await?.as_deref() == Some("entered"));
        ensure!(mounted()?);
        exercise_input(&mut session, trial).await?;
        let response = session.reply().await?;
        let end = now_micros()?;
        assert_eq!(response.error(), "Drop files onto a writable folder");
        ensure!(!mounted()?);
        println!("Refused drop {start} {end}");
    }
    Ok(())
}
