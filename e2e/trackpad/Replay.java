package com.carriez.flutter_hbb;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.SystemClock;
import android.view.InputDevice;
import android.view.MotionEvent;
import android.view.View;

import java.util.concurrent.atomic.AtomicReference;

/** Installed only in the disposable test APK. Dispatch through the real Android activity. */
public final class Replay extends Instrumentation {
    private static final String ACTION = "com.carriez.flutter_hbb.TRACKPAD_TEST";
    private static final String PAD = "RustDesk test touchpad";
    private static final int NO_DEVICE = -1;
    private static final int FRAME_MS = 48;
    private static final int LONG_PRESS_MS = 750, TAP_GAP_MS = 350, DOUBLE_TAP_GAP_MS = 100;
    private static final int X = 330, Y = 560;
    private static final int PAN_START = 4, PAN_UPDATE = 5, PAN_END = 6;
    private static final int POINTER_MOVE = 0, LEFT_DOWN = 9, LEFT_MOVE = 8, LEFT_UP = 10;
    private static final int DRAG_DISTANCE = 80;
    private static final int POINTER_X = X + 2 * DRAG_DISTANCE, POINTER_Y = Y + DRAG_DISTANCE;
    private final StringBuffer touches = new StringBuffer();
    private final StringBuffer points = new StringBuffer();
    private Activity activity;
    private int pad;
    private long down;

    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        start();
    }

    @Override public void onStart() {
        Context context = getTargetContext();
        Intent launch = context.getPackageManager().getLaunchIntentForPackage(context.getPackageName());
        activity = startActivitySync(launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        pad = findPad();
        HandlerThread worker = new HandlerThread("event-replay");
        worker.start();
        BroadcastReceiver receiver = new BroadcastReceiver() {
            @Override public void onReceive(Context c, Intent request) {
                try {
                    String result = execute(request.getStringExtra("frames"));
                    setResult(Activity.RESULT_OK, result, null);
                } catch (RuntimeException error) {
                    setResult(Activity.RESULT_CANCELED, error.toString(), null);
                }
            }
        };
        IntentFilter filter = new IntentFilter(ACTION);
        Handler handler = new Handler(worker.getLooper());
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            context.registerReceiver(receiver, filter, "android.permission.DUMP", handler,
                    Context.RECEIVER_EXPORTED);
        } else {
            context.registerReceiver(receiver, filter, "android.permission.DUMP", handler);
        }
    }

    static int findPad() {
        for (int id : InputDevice.getDeviceIds()) {
            InputDevice device = InputDevice.getDevice(id);
            if (device != null && PAD.equals(device.getName()) &&
                    device.supportsSource(InputDevice.SOURCE_TOUCHPAD)) return id;
        }
        return NO_DEVICE;
    }

    private String execute(String input) {
        if ("ready".equals(input)) return pad == NO_DEVICE ? "no-pad" : "touchpad";
        if (input.startsWith("receiver")) return receiver(input);
        for (String row : input.split("/")) {
            String[] parts = row.split(",");
            MotionEvent event = frame(parts);
            try {
                onUi(() -> dispatch(event));
            } finally {
                event.recycle();
            }
            SystemClock.sleep(delayAfter(parts));
        }
        return "dispatched";
    }

    private int delayAfter(String[] parts) {
        if (parts.length == 5) return FRAME_MS;
        switch (parts[5]) {
            case "hold": return LONG_PRESS_MS;
            case "gap": return TAP_GAP_MS;
            case "double": return DOUBLE_TAP_GAP_MS;
            default: throw new IllegalArgumentException("Unknown gesture timing");
        }
    }

    private void onUi(Runnable task) {
        AtomicReference<RuntimeException> failure = new AtomicReference<>();
        runOnMainSync(() -> {
            try {
                task.run();
            } catch (RuntimeException error) {
                failure.set(error);
            }
        });
        if (failure.get() != null) throw failure.get();
    }

    private void dispatch(MotionEvent event) {
        if (!activity.hasWindowFocus()) throw new IllegalStateException("No app focus");
        int action = event.getActionMasked();
        if (action == MotionEvent.ACTION_HOVER_MOVE || action == MotionEvent.ACTION_SCROLL) {
            activity.dispatchGenericMotionEvent(event);
        } else {
            activity.dispatchTouchEvent(event);
        }
    }

    private MotionEvent frame(String[] parts) {
        String kind = parts[0];
        int action = Integer.parseInt(parts[1]);
        int buttons = Integer.parseInt(parts[2]);
        long now = SystemClock.uptimeMillis();
        if (action == MotionEvent.ACTION_DOWN || action == MotionEvent.ACTION_HOVER_MOVE)
            down = now;
        MotionEvent.PointerProperties pointer = new MotionEvent.PointerProperties();
        pointer.id = 0;
        pointer.toolType = kind.equals("mouse") ? MotionEvent.TOOL_TYPE_MOUSE : MotionEvent.TOOL_TYPE_FINGER;
        MotionEvent.PointerCoords point = new MotionEvent.PointerCoords();
        point.x = Float.parseFloat(parts[3]);
        point.y = Float.parseFloat(parts[4]);
        if (action == MotionEvent.ACTION_SCROLL) point.setAxisValue(MotionEvent.AXIS_VSCROLL, 1);
        MotionEvent.PointerProperties[] pointers = {pointer};
        MotionEvent.PointerCoords[] points = {point};
        int device = kind.equals("pad") || kind.equals("swipe") ? pad : NO_DEVICE;
        if (kind.equals("swipe") || kind.equals("unlisted")) {
            if (Build.VERSION.SDK_INT < 34 || (kind.equals("swipe") && device == NO_DEVICE))
                throw new IllegalStateException("Classified input lacks the requested device or API");
            MotionEvent swipe = MotionEvent.obtain(down, now, action, 1, pointers, points, 0,
                    buttons, 1, 1, device, 0, InputDevice.SOURCE_MOUSE, 0, 0,
                    MotionEvent.CLASSIFICATION_TWO_FINGER_SWIPE);
            boolean advertised = swipe.getDevice() != null &&
                    swipe.getDevice().supportsSource(InputDevice.SOURCE_TOUCHPAD);
            if (advertised != kind.equals("swipe") ||
                    swipe.getClassification() != MotionEvent.CLASSIFICATION_TWO_FINGER_SWIPE)
                throw new IllegalStateException("Lost swipe classification or device");
            return swipe;
        }
        int source = kind.equals("touch") ? InputDevice.SOURCE_TOUCHSCREEN : InputDevice.SOURCE_MOUSE;
        return MotionEvent.obtain(down, now, action, 1, pointers, points, 0, buttons,
                1, 1, device, 0, source, 0);
    }

    private String receiver(String command) {
        InputService service = InputService.Companion.getCtx();
        if (service == null) return "no-service";
        if ("receiver-init".equals(command)) {
            onUi(() -> {
                View target = new View(activity);
                target.setOnTouchListener((view, event) -> {
                    touches.append(event.getActionMasked()).append(',');
                    points.append(event.getActionMasked()).append(':')
                            .append(Math.round(event.getRawX())).append(':')
                            .append(Math.round(event.getRawY())).append(',');
                    return true;
                });
                activity.setContentView(target);
            });
            return "listening";
        }
        if ("receiver-read".equals(command)) return "touches-" + touches;
        if ("receiver-points".equals(command)) return "points-" + points;
        touches.setLength(0);
        points.setLength(0);
        if (command.startsWith("receiver-extra-")) {
            receiverExtra(service, command);
            return "sent";
        }
        if (!command.equals("receiver-orphan")) sendPan(service, PAN_START);
        sendPan(service, PAN_UPDATE);
        if (!command.equals("receiver-interrupt")) sendPan(service, PAN_END);
        return "sent";
    }

    private void sendPan(InputService service, int mask) {
        final int distance = 80;
        onUi(() -> {
            if (mask == PAN_UPDATE) service.onTouchInput(mask, 0, distance);
            else service.onTouchInput(mask, X, mask == PAN_START ? Y : Y - distance);
        });
        SystemClock.sleep(FRAME_MS);
    }

    private void receiverExtra(InputService service, String command) {
        switch (command) {
            case "receiver-extra-mouse":
            case "receiver-extra-mouse-break":
            case "receiver-extra-mouse-pan":
                mouseDrag(service, command);
                break;
            case "receiver-extra-pan-control":
            case "receiver-extra-pan-hover":
            case "receiver-extra-pan-press":
                finishPan(service, command);
                break;
            case "receiver-extra-start-break":
                sendPan(service, PAN_START);
                onUi(service::onInterrupt);
                break;
            case "receiver-extra-live-break":
                sendPan(service, PAN_START);
                sendPan(service, PAN_UPDATE);
                onUi(service::onInterrupt);
                break;
            case "receiver-extra-end":
                sendPan(service, PAN_END);
                break;
            case "receiver-extra-update":
                sendPan(service, PAN_UPDATE);
                break;
            case "receiver-extra-empty":
                sendPan(service, PAN_START);
                sendPan(service, PAN_END);
                break;
            default:
                throw new IllegalArgumentException("Unknown service check");
        }
    }

    private void finishPan(InputService service, String command) {
        sendPan(service, PAN_START);
        sendPan(service, PAN_UPDATE);
        SystemClock.sleep(FRAME_MS);
        if (!command.endsWith("-control")) {
            service.onMouseInput(POINTER_MOVE, POINTER_X, POINTER_Y);
        }
        if (command.endsWith("-press")) {
            service.onMouseInput(LEFT_DOWN, POINTER_X, POINTER_Y);
            SystemClock.sleep(TAP_GAP_MS);
            service.onMouseInput(LEFT_UP, POINTER_X, POINTER_Y);
        } else {
            onUi(service::onInterrupt);
        }
    }

    private void mouseDrag(InputService service, String command) {
        // Real mouse input is received on a worker while interrupts run on the UI thread.
        service.onMouseInput(POINTER_MOVE, X, Y);
        service.onMouseInput(LEFT_DOWN, X, Y);
        SystemClock.sleep(FRAME_MS);
        service.onMouseInput(LEFT_MOVE, X + DRAG_DISTANCE, Y);
        SystemClock.sleep(FRAME_MS);
        if (command.endsWith("-break")) onUi(service::onInterrupt);
        if (command.endsWith("-pan")) {
            sendPan(service, PAN_START);
            sendPan(service, PAN_UPDATE);
            sendPan(service, PAN_END);
        }
        service.onMouseInput(LEFT_MOVE, X + DRAG_DISTANCE, Y + DRAG_DISTANCE);
        SystemClock.sleep(FRAME_MS);
        service.onMouseInput(LEFT_UP, X + DRAG_DISTANCE, Y + DRAG_DISTANCE);
    }
}
