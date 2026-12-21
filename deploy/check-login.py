from pathlib import Path
import base64
import ssl
import httpx

root = Path(__file__).resolve().parents[1]
password = (root / "lan/login.env").read_text().strip().split("=", 1)[1]
with httpx.Client(base_url="https://192.168.5.100:18080", trust_env=False,
                  verify=ssl.create_default_context(cafile=str(root / "lan/whatsapp-mcp.crt"))) as c:
    for path in ("/login", "/api/login"):
        assert c.get(path).status_code == 401
        assert c.get(path, auth=("admin", "wrong")).status_code == 401
    c.auth = ("admin", password)
    assert c.get("/api/send").status_code == 404
    assert c.post("/api/reconnect").status_code == 404
    assert c.get("/login", headers={"Origin": "https://example.org"}).status_code == 403
    assert c.get("/login", headers={"Host": "example.org"}).status_code == 421
    assert "Collega WhatsApp" in c.get("/login").text
    response = c.get("/api/login")
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    if data["qr_available"]:
        assert base64.b64decode(data["qr_png_base64"]).startswith(b"\x89PNG")
    print("HTTPS, autenticazione e isolamento API verificati.", data["state"])
