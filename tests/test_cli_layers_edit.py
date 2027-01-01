"""LAY-08 图层编辑 CLI 契约：update / order / sort-by-depth / png。"""
from __future__ import annotations

import json

from app.integrated_app import cli
from app.integrated_app import cli_remote as rmt


class _Resp:
    status_code = 200
    headers = {"content-type": "application/json"}
    content = b"png-bytes"
    text = ""

    def json(self):
        return {"ok": True}


class _Client:
    def __init__(self):
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def patch(self, url, json=None):
        self.calls.append(("PATCH", url, json))
        return _Resp()

    def put(self, url, json=None):
        self.calls.append(("PUT", url, json))
        return _Resp()

    def post(self, url):
        self.calls.append(("POST", url, None))
        return _Resp()

    def get(self, url):
        self.calls.append(("GET", url, None))
        return _Resp()


def _run(monkeypatch, argv: list[str]):
    client = _Client()
    monkeypatch.setattr(cli, "_resolve_remote", lambda args: "http://127.0.0.1:1")
    monkeypatch.setattr(rmt, "_client", lambda remote: client)
    args = cli.build_parser().parse_args(argv)
    code = cli._dispatch(args.command, args.action, args, True)
    return code, client


def test_layers_update_sends_name_and_visibility(monkeypatch, capsys):
    code, client = _run(monkeypatch, ["layers", "update", "job1", "layer1", "--name", "头发", "--hidden"])
    assert code == 0
    assert client.calls == [
        ("PATCH", "/api/jobs/job1/layers/layer1", {"name": "头发", "visible": False})
    ]
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_layers_order_and_sort_by_depth(monkeypatch):
    code, client = _run(monkeypatch, ["layers", "order", "job1", "a", "b"])
    assert code == 0
    assert client.calls[-1] == ("PUT", "/api/jobs/job1/layers/order", {"ids": ["a", "b"]})

    code, client = _run(monkeypatch, ["layers", "sort-by-depth", "job1"])
    assert code == 0
    assert client.calls[-1] == ("POST", "/api/jobs/job1/sort-by-depth", None)


def test_layers_png_writes_bytes(monkeypatch, tmp_path):
    code, client = _run(
        monkeypatch,
        ["layers", "png", "job1", "layer1", "--output-dir", str(tmp_path)],
    )
    assert code == 0
    assert client.calls[-1] == ("GET", "/api/jobs/job1/layers/layer1/png", None)
    assert (tmp_path / "layer1.png").read_bytes() == b"png-bytes"


def test_layers_update_requires_a_change(monkeypatch, capsys):
    code, _ = _run(monkeypatch, ["layers", "update", "job1", "layer1"])
    assert code == 2
    assert json.loads(capsys.readouterr().out)["error_code"] == "USAGE_ERROR"
