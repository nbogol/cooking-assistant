from config import load


def test_environment_overrides_the_address(monkeypatch):
    monkeypatch.setenv("COOKING_HOST", "0.0.0.0")
    monkeypatch.setenv("COOKING_PORT", "8081")
    monkeypatch.setenv("COOKING_ALLOWED_HOSTS", "mele01, 10.1.1.132")
    server = load().server
    assert (server.host, server.port) == ("0.0.0.0", 8081)
    assert server.allowed_hosts == ["mele01", "10.1.1.132"]
