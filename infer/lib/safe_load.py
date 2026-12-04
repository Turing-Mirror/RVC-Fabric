"""Safe model/checkpoint loading helpers for RVC.

Untrusted .pth files can execute arbitrary code via pickle when loaded with
plain torch.load. Require weights_only and fail closed; always validate paths
against an allowed root directory.
"""

from __future__ import annotations

import logging
import hashlib
import importlib
import io
import os
import pickle
from pathlib import Path
from typing import Any, Optional, Union

logger = logging.getLogger(__name__)

PathLike = Union[str, os.PathLike]

# Inspected GLOBAL opcodes in the exact bundled/upstream HuBERT checkpoint.
# A role only selects a candidate profile; its bytes must match the pinned hash.
_BUNDLED_CHECKPOINTS = {
    "hubert": {
        "sha256": "f54b40fd2802423a5643779c4861af1e9ee9c1564dc9d32f54f20b5ffba7db96",
        "globals": (
            ("collections", "OrderedDict"),
            ("fairseq.data.dictionary", "Dictionary"),
            ("torch", "FloatStorage"),
            ("torch", "HalfStorage"),
            ("torch._utils", "_rebuild_tensor_v2"),
        ),
    },
}


def _bundled_pickle(globals_):
    """Resolve code-owned names only; pickle cannot request other globals."""
    from infer.lib.checkpoint_data import restricted_pickle
    allowed = {(module, name): getattr(importlib.import_module(module), name)
               for module, name in globals_}
    return restricted_pickle(allowed, "bundled")


def resolve_under_root(root: PathLike, user_path: PathLike) -> Path:
    """Resolve user_path under root; raise ValueError on path traversal."""
    if root is None or str(root).strip() == "":
        raise ValueError("root directory is not configured")
    root_p = Path(root).expanduser().resolve()
    # Treat bare names as relative to root; strip accidental absolute prefixes
    name = os.path.basename(str(user_path).replace("\\", "/"))
    if not name or name in (".", ".."):
        raise ValueError(f"invalid path component: {user_path!r}")
    # If caller passed a path that already lives under root, allow it
    candidate = Path(user_path)
    if candidate.is_absolute() or os.path.dirname(str(user_path).replace("\\", "/")):
        try:
            resolved = candidate.expanduser().resolve()
            resolved.relative_to(root_p)
            return resolved
        except (ValueError, OSError):
            # Fall back to basename under root
            pass
    resolved = (root_p / name).resolve()
    try:
        resolved.relative_to(root_p)
    except ValueError as e:
        raise ValueError(
            f"path escapes allowed root {root_p}: {user_path!r}"
        ) from e
    return resolved


def safe_model_path(weight_root: Optional[str], sid: str) -> str:
    """Build an absolute model path for a voice weight file name (sid)."""
    if not sid or not str(sid).strip():
        raise ValueError("model name (sid) is empty")
    sid = str(sid).strip()
    root = weight_root or os.getenv("weight_root") or "assets/weights"
    path = resolve_under_root(root, sid)
    if not path.is_file():
        # allow missing extension handling only for existence check by caller
        pass
    return str(path)


class UnsafeCheckpointError(RuntimeError):
    message_code = "model.safeLoadRejected"

    def __init__(self, path, error):
        from tools.msg_codes import fallback_message
        self.message_params = {"name": os.path.basename(str(path)), "error": str(error)}
        super().__init__(fallback_message(self.message_code, self.message_params))


def safe_torch_load(path: PathLike, map_location: Any = "cpu", *,
                    weights_only: Optional[bool] = None, mmap: bool = False,
                    safe_globals: tuple = (), bundled_role: Optional[str] = None,
                    checkpoint_kind: Optional[str] = None) -> Any:
    """Fail closed; no caller may opt into executable pickle deserialization.

    An exact bundled hash may use its code-owned restricted unpickler, including
    on PyTorch 2.0. Separation metadata may use fixed data-only adapters; other
    files retain weights_only=True. Never derive an allowlist from untrusted
    file content or accept a caller's unrestricted opt-out.
    """
    import torch
    import tarfile
    import zipfile

    path = str(path)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"checkpoint not found: {path}")
    try:
        if weights_only is False:
            raise ValueError("unrestricted checkpoint loading is disabled")
        loader = getattr(torch, "_rvc_restricted_original_load", torch.load)
        profile = _BUNDLED_CHECKPOINTS.get(bundled_role)
        if profile is not None:
            # Hash the opened file once. Only these immutable bytes, never the
            # pathname again, enter the compatibility deserializer on a match.
            with open(path, "rb") as source:
                contents = source.read()
            if hashlib.sha256(contents).hexdigest() == profile["sha256"]:
                return loader(io.BytesIO(contents), map_location=map_location,
                              weights_only=False, pickle_module=_bundled_pickle(profile["globals"]))
            del contents
        # Older PyTorch can route even a weights_only load into TorchScript or
        # its unsafe legacy TAR reader. Neither format is accepted here.
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                if any("/code/" in name or name.endswith("/constants.pkl") for name in archive.namelist()):
                    raise ValueError("TorchScript archives are not supported")
        elif tarfile.is_tarfile(path):
            raise ValueError("legacy TAR checkpoints are not supported")
        if safe_globals:
            add = getattr(torch.serialization, "add_safe_globals", None)
            if add is None:
                raise RuntimeError("this Runtime cannot safely load checkpoint metadata; update the Runtime")
            add(list(safe_globals))
        # Avoid mapped checkpoint handles surviving a refused pickle on Windows.
        # Keep the argument for callers, but use the same restricted reader for
        # ZIP and the supported legacy pickle-stream format.
        try:
            return loader(path, map_location=map_location, weights_only=True)
        except pickle.UnpicklingError:
            if checkpoint_kind != "separation":
                raise
            # This is still restricted deserialization, with an exact name
            # table and inert metadata adapters. Never retry with plain pickle.
            from infer.lib.checkpoint_data import separation_pickle
            return loader(path, map_location=map_location, weights_only=False,
                          pickle_module=separation_pickle())
    except Exception as error:
        raise UnsafeCheckpointError(path, error) from error


def safe_hubert_load(filenames, **kwargs):
    """Give fairseq an already restricted-loaded state; it must not reload it."""
    install_checkpoint_policy()
    from fairseq import checkpoint_utils
    from fairseq.data.dictionary import Dictionary
    state = safe_torch_load(filenames[0], safe_globals=(Dictionary,), bundled_role="hubert")
    if state.get("cfg") is not None:
        from omegaconf import OmegaConf
        from inspect import signature
        # OmegaConf 2.0.6 has no flags argument. The pinned file's cfg contains
        # primitives; Dictionary lives in task_state. Keep newer API behaviour.
        options = {"flags": {"allow_objects": True}} if "flags" in signature(OmegaConf.create).parameters else {}
        state["cfg"] = OmegaConf.create(state["cfg"], **options)
    state = checkpoint_utils._upgrade_state_dict(state)
    return checkpoint_utils.load_model_ensemble_and_task(filenames, state=state, **kwargs)


# 训练检查点（train.py 存进 logs/<实验>/ 的 G_*.pth / D_*.pth）里有这些键，
# 可用的音色模型里没有。用来把两者分开。
_TRAIN_CKPT_KEYS = ("model", "optimizer", "iteration", "learning_rate")


def check_voice_ckpt(cpt: Any, path: PathLike = "") -> None:
    """确认这份 .pth 是能直接用的音色模型，不是训练中间检查点。

    音色模型是 ``{"weight": ..., "config": [...], ...}``；训练检查点是
    ``{"model": ..., "optimizer": ..., "iteration": ...}``，两者都叫 .pth，
    体积还差着七八倍，用户分不出来很正常。

    以前不检查，直接 ``cpt["config"][-1]``，用户选错文件时收到的是::

        加载模型失败：'config'

    这句话既没说错在哪，也没说该怎么办（26.8.20 用户诊断包：连着四次都栽在
    同一个 G_35200.pth 上）。这里把话说清楚，并指向真正能解决的那个功能。
    """
    name = os.path.basename(str(path or "")) or "所选文件"
    if not isinstance(cpt, dict):
        raise RuntimeError(f"{name} 不是音色模型：文件里不是权重字典。")
    if "weight" in cpt and "config" in cpt:
        return
    if any(k in cpt for k in _TRAIN_CKPT_KEYS):
        raise RuntimeError(
            f"{name} 是训练过程中的存档（G_ / D_ 开头那种），不能直接当音色用。\n"
            "请在训练窗「进阶设置 → 模型提取」里把它转成音色模型，"
            "或者改选训练完成后生成的那个音色 .pth。"
        )
    missing = "、".join(k for k in ("weight", "config") if k not in cpt)
    raise RuntimeError(f"{name} 不是 RVC 音色模型：缺少 {missing}。")


def install_checkpoint_policy():
    """Apply the same restriction to third-party loaders in this worker process."""
    import torch
    if hasattr(torch, "_rvc_restricted_original_load"):
        return
    original = torch.load

    def restricted_load(path, map_location=None, pickle_module=None, *, weights_only=None, mmap=None, **kwargs):
        if pickle_module is not None or kwargs:
            raise UnsafeCheckpointError(path, "custom pickle deserializers are not supported")
        return safe_torch_load(path, map_location, weights_only=weights_only, mmap=bool(mmap))

    torch._rvc_restricted_original_load = original
    torch.load = restricted_load
