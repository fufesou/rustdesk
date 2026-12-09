package org.rustdesk.qa.clipboard;

import android.app.Activity;
import android.app.Instrumentation;
import android.app.UiAutomation;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.graphics.Rect;
import android.os.Build;
import android.os.Bundle;
import android.text.Spanned;
import android.util.Xml;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.EditText;

import org.json.JSONObject;
import org.xmlpull.v1.XmlSerializer;

import java.io.FileOutputStream;
import java.io.IOException;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;

public final class Probe extends Activity {
    private EditText field;
    private String lastRun = "";

    public static final class Inspect extends Instrumentation {
        @Override public void onCreate(Bundle arguments) {
            super.onCreate(arguments);
            start();
        }

        @Override public void onStart() {
            Bundle result = new Bundle();
            try {
                UiAutomation ui = getUiAutomation(UiAutomation.FLAG_DONT_SUPPRESS_ACCESSIBILITY_SERVICES);
                AccessibilityNodeInfo root = ui == null ? null : ui.getRootInActiveWindow();
                result.putString("hierarchy", root == null ? "<hierarchy></hierarchy>" : serialize(root));
                finish(Activity.RESULT_OK, result);
            } catch (IOException | RuntimeException error) {
                result.putString("inspection_error", error.getClass().getSimpleName());
                finish(Activity.RESULT_CANCELED, result);
            }
        }

        private static String serialize(AccessibilityNodeInfo root) throws IOException {
            StringWriter tree = new StringWriter();
            XmlSerializer serializer = Xml.newSerializer();
            serializer.setOutput(tree);
            serializer.startTag(null, "hierarchy");
            appendNode(serializer, root);
            serializer.endTag(null, "hierarchy");
            serializer.flush();
            return tree.toString();
        }

        private static void appendNode(XmlSerializer xml, AccessibilityNodeInfo node)
                throws IOException {
            Rect bounds = new Rect();
            node.getBoundsInScreen(bounds);
            xml.startTag(null, "node");
            attribute(xml, "package", node.getPackageName());
            attribute(xml, "class", node.getClassName());
            attribute(xml, "text", node.getText());
            attribute(xml, "content-desc", node.getContentDescription());
            xml.attribute(null, "enabled", Boolean.toString(node.isEnabled()));
            xml.attribute(null, "bounds", bounds.toShortString());
            for (int index = 0; index < node.getChildCount(); index++) {
                AccessibilityNodeInfo child = node.getChild(index);
                if (child != null && child.isVisibleToUser()) appendNode(xml, child);
            }
            xml.endTag(null, "node");
        }

        private static void attribute(XmlSerializer xml, String name, CharSequence value)
                throws IOException {
            xml.attribute(null, name, value == null ? "" : value.toString());
        }
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        field = new EditText(this);
        field.setShowSoftInputOnFocus(false);
        setContentView(field);
        field.requestFocus();
    }

    @Override protected void onNewIntent(Intent request) {
        super.onNewIntent(request);
        setIntent(request);
        if (hasWindowFocus()) field.post(this::runRequest);
    }

    @Override public void onWindowFocusChanged(boolean focused) {
        super.onWindowFocusChanged(focused);
        if (focused) field.post(this::runRequest);
    }

    private void apply(ClipboardManager board, String operation, String marker) {
        if ("put".equals(operation)) {
            board.setPrimaryClip(ClipData.newPlainText("QA", marker));
        } else if ("clear".equals(operation)) {
            if (Build.VERSION.SDK_INT >= 28) board.clearPrimaryClip();
            else board.setPrimaryClip(ClipData.newPlainText("QA", ""));
        } else if (!"read".equals(operation)) {
            throw new IllegalArgumentException("Unknown operation");
        }
    }

    private void runRequest() {
        String run = getIntent().getStringExtra("run");
        if (run == null || run.equals(lastRun) || !hasWindowFocus()) return;
        lastRun = run;
        JSONObject result = new JSONObject();
        try {
            String marker = getIntent().getStringExtra("marker");
            ClipboardManager board = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            apply(board, getIntent().getStringExtra("op"), marker);
            ClipData data = board.getPrimaryClip();
            field.setText("");
            field.onTextContextMenuItem(android.R.id.paste);
            Spanned pasted = field.getText();
            result.put("run", run);
            result.put("count", data == null ? 0 : data.getItemCount());
            result.put("matches", pasted.toString().equals(marker));
            result.put("empty", pasted.length() == 0);
            result.put("htmlMatches", data != null && data.getItemCount() > 0
                    && ("<b>" + marker + "</b>").equals(data.getItemAt(0).getHtmlText()));
            try (FileOutputStream out = openFileOutput("result", MODE_PRIVATE)) {
                out.write(result.toString().getBytes(StandardCharsets.UTF_8));
            }
        } catch (Exception failure) {
            throw new IllegalStateException("Clipboard QA request failed", failure);
        }
    }
}
