package com.carriez.flutter_hbb;

import android.os.SystemClock;
import android.view.InputDevice;
import android.view.MotionEvent;

/** Adds two-finger frames to the existing test APK's single-pointer driver. */
final class Pinch {
    private static final int FINGERS = 2;
    private static final int SECOND = 1 << MotionEvent.ACTION_POINTER_INDEX_SHIFT;

    static MotionEvent frame(String[] parts, long down) {
        int action = Integer.parseInt(parts[1]);
        if (action == MotionEvent.ACTION_POINTER_DOWN || action == MotionEvent.ACTION_POINTER_UP) {
            action |= SECOND;
        }
        MotionEvent.PointerProperties[] fingers = new MotionEvent.PointerProperties[FINGERS];
        MotionEvent.PointerCoords[] points = new MotionEvent.PointerCoords[FINGERS];
        // A pair carries right X, left X and the common Y in place of buttons, X and Y.
        for (int i = 0; i < FINGERS; i++) {
            fingers[i] = new MotionEvent.PointerProperties();
            fingers[i].id = i;
            fingers[i].toolType = MotionEvent.TOOL_TYPE_FINGER;
            points[i] = new MotionEvent.PointerCoords();
            points[i].x = Float.parseFloat(parts[i == 0 ? 3 : 2]);
            points[i].y = Float.parseFloat(parts[4]);
            points[i].pressure = 1;
        }
        return MotionEvent.obtain(down, SystemClock.uptimeMillis(), action, FINGERS,
                fingers, points, 0, 0, 1, 1, -1, 0, InputDevice.SOURCE_TOUCHSCREEN, 0);
    }
}
