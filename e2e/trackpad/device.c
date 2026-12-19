// Register a touchpad in the emulator. Android must resolve MotionEvent.getDevice()
// against this device before the classified swipe tests can run.
#include <fcntl.h>
#include <linux/uinput.h>
#include <stdio.h>
#include <sys/ioctl.h>
#include <unistd.h>

enum { SLOT_MAX = 4, ID_MAX = 65535, WIDTH = 1200, HEIGHT = 800, UNITS_PER_MM = 10 };

static int axis(int fd, int code, int maximum) {
    struct uinput_abs_setup spec = {.code = code, .absinfo.maximum = maximum};
    if (code == ABS_MT_POSITION_X || code == ABS_MT_POSITION_Y)
        spec.absinfo.resolution = UNITS_PER_MM;
    if (ioctl(fd, UI_SET_ABSBIT, code) < 0) return -1;
    return ioctl(fd, UI_ABS_SETUP, &spec);
}

static int configure(int fd) {
    const int keys[] = {BTN_LEFT, BTN_TOUCH, BTN_TOOL_FINGER, BTN_TOOL_DOUBLETAP};
    if (ioctl(fd, UI_SET_EVBIT, EV_KEY) < 0) return -1;
    for (size_t i = 0; i < sizeof(keys) / sizeof(keys[0]); i++)
        if (ioctl(fd, UI_SET_KEYBIT, keys[i]) < 0) return -1;
    if (ioctl(fd, UI_SET_PROPBIT, INPUT_PROP_POINTER) < 0 ||
        ioctl(fd, UI_SET_PROPBIT, INPUT_PROP_BUTTONPAD) < 0 ||
        ioctl(fd, UI_SET_EVBIT, EV_ABS) < 0) return -1;
    if (axis(fd, ABS_MT_SLOT, SLOT_MAX) < 0 ||
        axis(fd, ABS_MT_TRACKING_ID, ID_MAX) < 0 ||
        axis(fd, ABS_MT_POSITION_X, WIDTH) < 0 ||
        axis(fd, ABS_MT_POSITION_Y, HEIGHT) < 0) return -1;
    struct uinput_setup setup = {.id.bustype = BUS_USB, .name = "RustDesk test touchpad"};
    if (ioctl(fd, UI_DEV_SETUP, &setup) < 0) return -1;
    return ioctl(fd, UI_DEV_CREATE);
}

int main(void) {
    int fd = open("/dev/uinput", O_WRONLY | O_NONBLOCK);
    if (fd < 0 || configure(fd) < 0) {
        perror("register touchpad");
        return 1;
    }
    puts("Registered RustDesk test touchpad");
    fflush(stdout);
    char stop;
    if (read(STDIN_FILENO, &stop, 1) < 0) {
        perror("wait for test");
        return 1;
    }
    return close(fd) < 0;
}
