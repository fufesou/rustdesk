"""Interrupt a real RustDesk connection with an active Wayland clipboard."""
from common import record

PRIMARY = "primary"
EXIT_TIMEOUT = 12
OLD_TEXT = "RD-QA-断线前"
OLD_PRIMARY = "RD-QA-primary-before-interruption"
NEW_TEXT = "RD-QA-重连后"


def interrupt(controller, host, session):
    controller.put(OLD_TEXT)
    host.expect(OLD_TEXT)
    host.put(OLD_PRIMARY, PRIMARY)
    controller.interrupt(session)
    host.expect("")
    host.expect("", PRIMARY)
    controller.expect(OLD_TEXT)
    record("Abrupt controller exit cleared both Wayland host selections and retained the controller copy")


def check_reconnected(controller, host):
    host.expect("")
    host.expect("", PRIMARY)
    controller.put(NEW_TEXT)
    host.expect(NEW_TEXT)
    host.put(NEW_TEXT + "-host")
    controller.expect(NEW_TEXT + "-host")
    controller.close()
    host.expect("")
    record("The reconnected session synchronized fresh text in both directions and cleared again when closed")


def interrupt_and_reconnect(controller, host, connect):
    session = connect()
    try:
        interrupt(controller, host, session)
    finally:
        if session.poll() is None:
            session.kill()
            session.wait(timeout=EXIT_TIMEOUT)
    controller.clear()
    session = connect()
    try:
        check_reconnected(controller, host)
    finally:
        if session.poll() is None:
            session.terminate()
            session.wait(timeout=EXIT_TIMEOUT)
