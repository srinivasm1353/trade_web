import pytest

from app.config import CredentialsError, find_credentials_file, load_credentials

TEXT = """fy_id = XA12345
app_id = ABCD1234EF-100
secret_key = S
redirect_uri = https://trade.fyers.in/api-login/redirect-uri/index.html
totp_key = JBSWY3DPEHPK3PXPJBSWY3DPEH
pin = 1234
"""


def test_found_in_project_folder(tmp_path):
    (tmp_path / "fyersLogin.txt").write_text(TEXT)
    assert load_credentials(tmp_path).fy_id == "XA12345"


def test_found_in_parent_when_zip_nested(tmp_path):
    inner = tmp_path / "Trade_web"
    inner.mkdir()
    (tmp_path / "fyersLogin.txt").write_text(TEXT)
    assert find_credentials_file(inner) == tmp_path / "fyersLogin.txt"


def test_notepad_double_extension_and_utf16(tmp_path):
    (tmp_path / "fyersLogin.txt.txt").write_text(TEXT, encoding="utf-16")
    assert load_credentials(tmp_path).pin == "1234"


def test_case_insensitive_name(tmp_path):
    (tmp_path / "FyersLogin.TXT").write_text(TEXT)
    assert load_credentials(tmp_path).app_id == "ABCD1234EF-100"


def test_env_override(tmp_path, monkeypatch):
    f = tmp_path / "elsewhere.txt"
    f.write_text(TEXT)
    monkeypatch.setenv("FYERS_LOGIN_FILE", str(f))
    assert find_credentials_file(tmp_path / "nowhere") == f


def test_missing_gives_clear_message(tmp_path):
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    with pytest.raises(CredentialsError, match="not found"):
        find_credentials_file(sub)


FORMATS = {
    "single_line_json": '{"fy_id": "XA12345", "app_id": "ABCD1234EF-100", "secret_key": "S3CRETKEY1", '
                        '"redirect_uri": "https://trade.fyers.in/api-login/redirect-uri/index.html", '
                        '"totp_key": "JBSWY3DPEHPK3PXPJBSWY3DPEH", "pin": "1234"}',
    "multiline_json": """{
  "client_id": "XA12345",
  "app_id": "ABCD1234EF-100",
  "secret_key": "S3CRETKEY1",
  "redirect_uri": "https://trade.fyers.in/api-login/redirect-uri/index.html",
  "totp_key": "JBSWY3DPEHPK3PXPJBSWY3DPEH",
  "pin": 1234
}""",
    "python_dict": "{'username': 'XA12345', 'client_id': 'ABCD1234EF-100', 'secret_key': 'S3CRETKEY1', "
                   "'redirect_uri': 'https://trade.fyers.in/api-login/redirect-uri/index.html', "
                   "'totp_key': 'JBSWY3DPEHPK3PXPJBSWY3DPEH', 'pin': '1234'}",
    "env_style": """FYERS_CLIENT_ID=XA12345
FYERS_APP_ID=ABCD1234EF
FYERS_APP_TYPE=100
FYERS_SECRET_KEY=S3CRETKEY1
FYERS_REDIRECT_URI=https://trade.fyers.in/api-login/redirect-uri/index.html
FYERS_TOTP_KEY=JBSWY3DPEHPK3PXPJBSWY3DPEH
FYERS_PIN=1234""",
    "python_vars": """# fyers keys
FY_ID = "XA12345"   # login id
APP_ID = "ABCD1234EF-100"
SECRET_KEY = "S3CRETKEY1"
REDIRECT_URI = "https://trade.fyers.in/api-login/redirect-uri/index.html"
TOTP_KEY = "JBSWY3DPEHPK3PXPJBSWY3DPEH"
PIN = "1234"
""",
    "values_only": """XA12345
ABCD1234EF-100
S3CRETKEY1
https://trade.fyers.in/api-login/redirect-uri/index.html
JBSWY3DPEHPK3PXPJBSWY3DPEH
1234""",
    "one_line_pairs": "user_id=XA12345, app_id=ABCD1234EF-100, app_secret=S3CRETKEY1, "
                      "redirect_url=https://trade.fyers.in/api-login/redirect-uri/index.html, "
                      "totp_secret=JBSWY3DPEHPK3PXPJBSWY3DPEH, mpin=1234",
    "colon_labels": """Client ID: XA12345
App ID: ABCD1234EF-100
Secret ID: S3CRETKEY1
Redirect URL: https://trade.fyers.in/api-login/redirect-uri/index.html
TOTP Secret: JBSW Y3DP EHPK 3PXP JBSW Y3DP EH
Pin: 1234""",
}


@pytest.mark.parametrize("name", FORMATS)
def test_many_layouts(name):
    from app.config import parse_credentials
    c = parse_credentials(FORMATS[name])
    assert c.fy_id == "XA12345", name
    assert c.app_id == "ABCD1234EF-100", name
    assert c.secret_key == "S3CRETKEY1", name
    assert c.redirect_uri == "https://trade.fyers.in/api-login/redirect-uri/index.html", name
    assert c.totp_key == "JBSWY3DPEHPK3PXPJBSWY3DPEH", name
    assert c.pin == "1234", name


def test_error_lists_key_names_not_values():
    from app.config import parse_credentials
    with pytest.raises(CredentialsError) as e:
        parse_credentials("fy_id = XA12345\nweird_name = TOPSECRETVALUE\n")
    assert "weird_name" in str(e.value) and "TOPSECRETVALUE" not in str(e.value)
