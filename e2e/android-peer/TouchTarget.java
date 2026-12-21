package org.rustdesk.test;

import android.app.Activity;
import android.os.Bundle;
import android.util.Log;
import android.view.MotionEvent;
import android.widget.TextView;

/** A foreground app on the disposable receiver. No RustDesk APIs or permissions. */
public final class TouchTarget extends Activity {
    private static final String TAG = "TrackpadTarget";

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        TextView target = new TextView(this);
        target.setText("Trackpad receiver test");
        target.setOnClickListener(view -> Log.i(TAG, "CLICK"));
        target.setOnLongClickListener(view -> {
            Log.i(TAG, "LONG_PRESS");
            return true;
        });
        target.setOnTouchListener((view, event) -> {
            int action = event.getActionMasked();
            if (action == MotionEvent.ACTION_DOWN || action == MotionEvent.ACTION_UP) {
                String phase = action == MotionEvent.ACTION_DOWN ? "DOWN" : "UP";
                Log.i(TAG, phase + " " + Math.round(event.getRawX()) + " "
                        + Math.round(event.getRawY()));
            } else if (action == MotionEvent.ACTION_CANCEL) {
                Log.i(TAG, "CANCEL");
            }
            return false;
        });
        setContentView(target);
    }

    @Override public void onBackPressed() {
        Log.i(TAG, "BACK");
    }
}
