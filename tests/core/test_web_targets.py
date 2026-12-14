from src.core.web_targets import assess_url_safety, extract_first_url


def test_assess_url_safety_flags_spoofing_shorteners_and_executables():
    assert assess_url_safety("https://github.com/openai").verdict == "safe"
    assert assess_url_safety("http://example.com").verdict == "caution"
    assert assess_url_safety("https://bit.ly/3xyz").verdict == "caution"
    assert assess_url_safety("https://google.com@evil.com/login").verdict == "unsafe"
    assert assess_url_safety("https://xn--pple-43d.com").verdict == "unsafe"
    assert assess_url_safety("https://example.com/dropper.apk").verdict == "unsafe"
    assert assess_url_safety("javascript:alert(1)").verdict == "unsafe"
    assert assess_url_safety("upi://pay?pa=someone@bank").verdict == "caution"


def test_extract_first_url():
    assert extract_first_url("check https://example.com/test?a=1 is safe") == "https://example.com/test?a=1"
    assert extract_first_url("no links here") is None
