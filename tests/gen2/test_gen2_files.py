import httpx
import pytest

from mavuno_import_api.gen2.config import Settings
from mavuno_import_api.gen2.errors import Code
from mavuno_import_api.gen2.media.files import MediaError, check_file, fetch, redact_url, strip_ref

SETTINGS = Settings()


def test_check_file():
    assert check_file(b"%PDF-1.7", SETTINGS).mime == "application/pdf"
    assert check_file(b"\xff\xd8\xff\xe0", SETTINGS).mime == "image/jpeg"
    # WebP: the registry's document store takes it. GIF it refuses, so it is refused here first.
    assert check_file(b"RIFF\x10\x00\x00\x00WEBPVP8 ", SETTINGS).extension == "webp"
    with pytest.raises(MediaError):
        check_file(b"GIF89a\x01\x00", SETTINGS)
    with pytest.raises(MediaError) as invalid:
        check_file(b"<html>", SETTINGS)
    assert invalid.value.code == Code.MEDIA_INVALID
    with pytest.raises(MediaError) as large:
        check_file(b"\xff\xd8\xff" + b"0" * SETTINGS.max_image_bytes, SETTINGS)
    assert large.value.code == Code.MEDIA_TOO_LARGE


@pytest.mark.parametrize("url", ["http://b.s3.amazonaws.com/a", "https://evil.example/a",
                                 "https://169.254.169.254/latest/meta-data"])
def test_fetch_only_from_allowed_sources(url):
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"x")))
    with pytest.raises(MediaError):
        fetch(url, client, SETTINGS)


def test_a_local_test_can_allow_http_from_its_own_minio():
    local = SETTINGS.model_copy(update={"media_allowed_schemes": ["https", "http"],
                                        "media_allowed_host_suffixes": [".amazonaws.com", "minio"]})
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"x")))
    assert fetch("http://minio:9000/pula-test-media/cert.png", client, local) == b"x"
    with pytest.raises(MediaError):  # the default stays https only
        fetch("http://minio:9000/pula-test-media/cert.png", client, SETTINGS)


@pytest.mark.parametrize(("status", "code", "transient"), [
    (403, Code.MEDIA_EXPIRED, False), (404, Code.MEDIA_EXPIRED, False),
    (302, Code.MEDIA_FETCH_FAILED, False), (503, Code.MEDIA_FETCH_FAILED, True),
])
def test_fetch_errors(status, code, transient):
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(status)))
    with pytest.raises(MediaError) as error:
        fetch("https://b.s3.amazonaws.com/a", client, SETTINGS)
    assert (error.value.code, error.value.transient) == (code, transient)


def test_fetch_stops_at_the_size_limit():
    big = b"0" * (SETTINGS.max_pdf_bytes + 1)
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=big)))
    with pytest.raises(MediaError) as error:
        fetch("https://b.s3.amazonaws.com/a", client, SETTINGS)
    assert error.value.code == Code.MEDIA_TOO_LARGE


def test_refs():
    node = {"lands": [{"id": 1, "cert": {"__media_ref": "c1"}}]}
    assert strip_ref(node, "c1") == {"lands": [{"id": 1}]}


def test_credentials_never_reach_logs():
    url = "https://b.s3.amazonaws.com/a.pdf?X-Amz-Signature=secret"
    assert "secret" not in redact_url(url)
