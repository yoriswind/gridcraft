package org.gridcraft.keyboardprobe;

import android.app.Activity;
import android.net.Uri;
import android.os.Bundle;
import android.view.WindowInsets;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;

public final class ProbeActivity extends Activity {
    private static final String ORIGIN = "http://127.0.0.1:8765";
    private volatile int keyboardBottom;

    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().getDecorView().setOnApplyWindowInsetsListener((view, insets) -> {
            int ime = WindowInsets.Type.ime();
            keyboardBottom = insets.isVisible(ime) ? insets.getInsets(ime).bottom : 0;
            return view.onApplyWindowInsets(insets);
        });
        WebView.setWebContentsDebuggingEnabled(true);
        WebView web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setDomStorageEnabled(true);
        web.getSettings().setUseWideViewPort(true);
        web.getSettings().setLoadWithOverviewMode(true);
        web.getSettings().setAllowFileAccess(false);
        web.getSettings().setAllowContentAccess(false);
        web.addJavascriptInterface(new KeyboardProbe(), "AndroidKeyboardProbe");
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri url = request.getUrl();
                return !"http".equals(url.getScheme()) || !"127.0.0.1".equals(url.getHost())
                    || url.getPort() != 8765;
            }
        });
        setContentView(web);
        web.loadUrl(ORIGIN + "/ime-control.html");
    }

    public final class KeyboardProbe {
        @JavascriptInterface
        public int bottomInset() {
            return keyboardBottom;
        }
    }
}
