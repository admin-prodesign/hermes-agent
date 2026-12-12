"""Cron delivery outside the gateway posts Mattermost MEDIA attachments.

``hermes cron run`` calls ``_standalone_send`` with each MEDIA file as
``(path, is_voice)``. A sender that only accepts a str or ``{"path": ...}``
passes the tuple to ``os.path.exists`` and posts nothing.
"""

import pytest

from gateway.config import PlatformConfig


class _Resp:
    def __init__(self, payload):
        self.status = 201
        self._payload = payload

    async def text(self):
        return ""

    async def json(self):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _Session:
    def __init__(self, *args, **kwargs):
        self.posts = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        if url.endswith("/api/v4/files"):
            index = sum(1 for posted, _kw in self.posts if posted.endswith("/api/v4/files"))
            return _Resp({"file_infos": [{"id": f"file-{index}"}]})
        return _Resp({"id": "post-1"})


@pytest.mark.asyncio
async def test_standalone_send_uploads_str_dict_tuple_and_list(tmp_path, monkeypatch):
    """A path string, a path dict, and a (path, is_voice) pair all attach.

    ``is_voice`` follows live ``send_voice``: the file is a normal upload.
    A missing pair is skipped and does not abort the post.
    """
    from plugins.platforms.mattermost import adapter as mm

    chart = tmp_path / "chart.png"
    diagram = tmp_path / "diagram.png"
    report = tmp_path / "report.pdf"
    clip = tmp_path / "clip.ogg"
    chart.write_bytes(b"png-chart")
    diagram.write_bytes(b"png-diagram")
    report.write_bytes(b"pdf-report")
    clip.write_bytes(b"ogg-voice")
    uploads = []
    real_form = mm._build_file_upload_form

    def _record_form(channel_id, file_data, filename, content_type=None):
        uploads.append((channel_id, file_data, filename, content_type))
        return real_form(channel_id, file_data, filename, content_type)

    monkeypatch.setattr(mm, "_build_file_upload_form", _record_form)
    sessions = []

    def _session(*args, **kwargs):
        session = _Session(*args, **kwargs)
        sessions.append(session)
        return session

    monkeypatch.setattr("aiohttp.ClientSession", _session)
    result = await mm._standalone_send(
        PlatformConfig(enabled=True, token="tok", extra={"url": "https://mm.example.com"}),
        "chan",
        "weekly note",
        thread_id="root-1",
        force_document=True,
        media_files=[
            str(chart),
            {"path": str(diagram)},
            (str(report), False),
            [str(clip), True],
            (str(tmp_path / "gone.pdf"), False),
        ],
    )

    assert result.get("success") is True, result
    assert result["message_id"] == "post-1"
    assert uploads == [
        ("chan", b"png-chart", "chart.png", None),
        ("chan", b"png-diagram", "diagram.png", None),
        ("chan", b"pdf-report", "report.pdf", None),
        ("chan", b"ogg-voice", "clip.ogg", None),
    ]
    session = sessions[0]
    file_posts = [kwargs for url, kwargs in session.posts if url.endswith("/api/v4/files")]
    text_posts = [kwargs for url, kwargs in session.posts if url.endswith("/api/v4/posts")]
    assert len(file_posts) == 4
    assert all(kwargs["data"] is not None for kwargs in file_posts)
    assert text_posts == [{
        "headers": {
            "Authorization": "Bearer tok",
            "Content-Type": "application/json",
        },
        "json": {
            "channel_id": "chan",
            "message": "weekly note",
            "root_id": "root-1",
            "file_ids": ["file-1", "file-2", "file-3", "file-4"],
        },
    }]
