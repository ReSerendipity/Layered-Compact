#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 ReSerendipity
# SPDX-License-Identifier: Apache-2.0
"""CLI 统一输出层：结构化结果信封 + 人类/JSON 双渲染器。

面向 AI agent 与自动化脚本：
- stdout 只承载结果数据，日志/警告一律走 stderr；
- ``--json`` 输出稳定 schema 的 JSON，便于 ``json.loads``；
- 语义化退出码，agent 可据此分支处理。

本模块不依赖 FastAPI / torch，可在纯 CLI 环境直接 import。
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from typing import Any

# 语义化退出码
EXIT_OK = 0
EXIT_BUSINESS_ERROR = 1  # 业务失败（推理失败、模型加载失败等）
EXIT_USAGE_ERROR = 2  # 参数错误（argparse 亦用 2）
EXIT_NOT_READY = 3  # 环境未就绪（模型/依赖/GPU 缺失）

# HTTP / AppError code → 语义退出码（ADR 记录完整映射表）
ERROR_CODE_EXIT: dict[str, int] = {
    "NOT_READY": EXIT_NOT_READY,
    "USAGE_ERROR": EXIT_USAGE_ERROR,
    "VALIDATION_ERROR": EXIT_USAGE_ERROR,
    "INVALID_IMAGE": EXIT_USAGE_ERROR,
    "UNSUPPORTED_IMAGE": EXIT_USAGE_ERROR,
    "UPLOAD_TOO_LARGE": EXIT_USAGE_ERROR,
    "NOT_FOUND": EXIT_USAGE_ERROR,
    "MODEL_NOT_READY": EXIT_NOT_READY,
    "OPTIONAL_CAPABILITY_UNAVAILABLE": EXIT_NOT_READY,
    "DEPTH_UNAVAILABLE": EXIT_NOT_READY,
    "ENGINE_RUN_FAILED": EXIT_BUSINESS_ERROR,
    "MODEL_LOAD_FAILED": EXIT_NOT_READY,
    "JOB_NOT_EDITABLE": EXIT_USAGE_ERROR,
    "LAYER_NAME_CONFLICT": EXIT_USAGE_ERROR,
    "EXPORT_FAILED": EXIT_BUSINESS_ERROR,
    "PSD_VERIFY_FAILED": EXIT_BUSINESS_ERROR,
    "INTERNAL_ERROR": EXIT_BUSINESS_ERROR,
}

# HTTP status → 错误码（HTTP 复用层用；CLI 直调层抛 AppError 时走 code 分支）
HTTP_STATUS_ERROR: dict[int, str] = {
    400: "INVALID_IMAGE",
    404: "NOT_FOUND",
    409: "MODEL_NOT_READY",
    413: "UPLOAD_TOO_LARGE",
    415: "UNSUPPORTED_IMAGE",
    422: "VALIDATION_ERROR",
    500: "INTERNAL_ERROR",
    502: "ENGINE_RUN_FAILED",
    503: "MODEL_LOAD_FAILED",
}


@dataclass
class Result:
    """命令执行结果的统一信封。"""

    ok: bool = True
    data: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    error_code: str = "BUSINESS_ERROR"
    warnings: list[str] = field(default_factory=list)
    command: str = ""

    @classmethod
    def success(cls, data: dict[str, Any] | None = None, **kwargs: Any) -> "Result":
        return cls(ok=True, data=dict(data or {}), **kwargs)

    @classmethod
    def failure(cls, error: str, error_code: str = "BUSINESS_ERROR", **kwargs: Any) -> "Result":
        return cls(ok=False, error=error, error_code=error_code, **kwargs)

    def to_dict(self) -> dict[str, Any]:
        """转换为键顺序稳定的 JSON 可序列化字典。"""
        payload: dict[str, Any] = {"ok": self.ok, "command": self.command}
        if self.ok:
            payload["data"] = self.data
        else:
            payload["error"] = self.error
            payload["error_code"] = self.error_code
        if self.warnings:
            payload["warnings"] = self.warnings
        return payload

    def exit_code(self) -> int:
        if self.ok:
            return EXIT_OK
        return ERROR_CODE_EXIT.get(self.error_code, EXIT_BUSINESS_ERROR)


_ORIGINAL_STDOUT = None


def begin_json_mode():
    """隔离 import/推理期的 stdout 污染：把 stdout 重定向到 stderr。

    须在导入有 print 副作用的依赖之前调用。返回原始 stdout 句柄，
    调用方用 ``end_json_mode`` 恢复（进程退出可省略）。
    """
    global _ORIGINAL_STDOUT
    if _ORIGINAL_STDOUT is None:
        _ORIGINAL_STDOUT = sys.stdout
        sys.stdout = sys.stderr
    return _ORIGINAL_STDOUT


def end_json_mode() -> None:
    """恢复 begin_json_mode 之前的 stdout（供进程内多次调用/测试使用）。"""
    global _ORIGINAL_STDOUT
    if _ORIGINAL_STDOUT is not None:
        sys.stdout = _ORIGINAL_STDOUT
        _ORIGINAL_STDOUT = None


def _result_stream():
    """承载结果数据的流（JSON 模式用原始 stdout）。"""
    return _ORIGINAL_STDOUT if _ORIGINAL_STDOUT is not None else sys.stdout


def emit(result: Result, as_json: bool, human_formatter=None) -> int:
    """渲染结果并返回进程退出码。"""
    if as_json:
        payload = json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=False)
        print(payload, file=_result_stream())
    elif human_formatter is not None:
        human_formatter(result)
    elif result.ok:
        for key, value in result.data.items():
            print(f"{key}: {value}")
    else:
        print(f"错误: {result.error}", file=sys.stderr)
        if result.error_code:
            print(f"错误码: {result.error_code}", file=sys.stderr)
    return result.exit_code()


def emit_warning(message: str) -> None:
    print(f"警告: {message}", file=sys.stderr)


__all__ = [
    "EXIT_OK",
    "EXIT_BUSINESS_ERROR",
    "EXIT_USAGE_ERROR",
    "EXIT_NOT_READY",
    "ERROR_CODE_EXIT",
    "HTTP_STATUS_ERROR",
    "Result",
    "begin_json_mode",
    "emit",
    "emit_warning",
    "end_json_mode",
]
