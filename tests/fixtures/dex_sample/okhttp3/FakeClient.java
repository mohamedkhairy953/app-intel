package okhttp3;

public class FakeClient {
    public String fetch(String url) {
        return normalize(url);
    }

    private String normalize(String url) {
        return url.trim();
    }
}
