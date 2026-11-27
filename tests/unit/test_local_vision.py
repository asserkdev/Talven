from src.llm.local_vision import LocalVisionProvider


class _Response:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self.data


class _Session:
    def __init__(self):
        self.payload = None

    def get(self, url, timeout):
        assert url.endswith("/v1/models")
        return _Response({"data": [{"id": "local-vision"}]})

    def post(self, url, json, timeout):
        assert url.endswith("/v1/chat/completions")
        self.payload = json
        return _Response({"choices": [{"message": {"content": "A test image."}}]})


def test_local_vision_turns_an_image_attachment_into_bounded_evidence(tmp_path):
    image = tmp_path / "diagram.jpg"
    image.write_bytes(b"fake-image-bytes")
    provider = LocalVisionProvider("http://127.0.0.1:18420")
    session = _Session()
    provider._session = session

    notes = provider.describe([str(image)])

    assert notes == ["- Vision analysis of diagram.jpg: A test image."]
    content = session.payload["messages"][0]["content"]
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_local_vision_ignores_non_images(tmp_path):
    note = tmp_path / "notes.txt"
    note.write_text("not an image", encoding="utf-8")
    provider = LocalVisionProvider()
    assert provider.describe([str(note)]) == []
