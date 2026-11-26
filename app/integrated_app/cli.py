#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 ReSerendipity
# SPDX-License-Identifier: Apache-2.0
"""Layered-Compact 统一命令行入口（S1 骨架，S2 扩展全功能）。

用法（S2 完整实现后）:
    layered --help
    layered models list --json
    layered system status --json
    layered layers run -i photo.png --json

设计契约：
- Result 信封 + Human/JSON 双输出 + 语义退出码，供人 / AI agent 自动化调用；
- ``--json`` 全局开关预提取，任意位置生效（含子命令之后）；
- 脚本直跑无包上下文时 sys.path 兜底 + 绝对导入；
- ``sys.exit(main())`` 保证退出码传到 shell。
"""

from __future__ import annotations

import argparse
import os
import sys

# 脚本直跑无包上下文时兜底：把项目根注入 sys.path。
# 安装态：本文件在 <root>/app/integrated_app/cli.py，上溯两级即 <root>。
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from app.integrated_app.cli_output import (  # noqa: E402
    EXIT_USAGE_ERROR,
    Result,
    begin_json_mode,
    emit,
    end_json_mode,
)

APP_VERSION = "0.1.0"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="layered",
        description="Layered-Compact CLI（本地动漫插画图层拆分与 PSD 导出）",
    )
    parser.add_argument("--version", action="version", version=f"layered {APP_VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)
    # S2 注册全部子命令族；S1 先占位以便 --help exit 0。
    sub.add_parser("models", help="模型盘点（S2 实现）")
    sub.add_parser("system", help="环境状态（S2 实现）")
    return parser


def main(argv: list[str] | None = None) -> int:
    """入口：管理 JSON 模式的 stdout 隔离生命周期。"""
    raw = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in raw
    if as_json:
        raw = [a for a in raw if a != "--json"]
        begin_json_mode()
    try:
        return _main_impl(raw, as_json)
    finally:
        if as_json:
            end_json_mode()


def _main_impl(raw: list[str], as_json: bool) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(raw)
    except SystemExit as exc:
        return EXIT_USAGE_ERROR if exc.code else 0

    if args.command in ("models", "system"):
        return emit(
            Result.failure(
                f"子命令 {args.command} 将在 S2 全功能扩展中交付",
                "NOT_READY",
                command=args.command,
            ),
            as_json,
        )
    parser.print_help()
    return EXIT_USAGE_ERROR


if __name__ == "__main__":
    sys.exit(main())
