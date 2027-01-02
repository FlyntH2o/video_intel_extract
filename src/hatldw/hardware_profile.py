"""Windows 硬件探测与本地 OCR/视觉模型五档推荐（标准库 ctypes，不新增依赖）。

DirectML 的 OCR device_id 始终由 video_intel_extract._gpu_provider() 从 ORT EP 设备读取；
本模块的 DXGI 序号/LUID 只用于硬件档位判定，不向 DirectML 传参。DXGI 不提供计算能力，
因此未知计算能力按保守策略处理，不推荐需要 CC >= 7.0 的 PaddleOCR-VL-1.8。
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

try:
    import winreg
except ImportError:  # pragma: no cover - 非 Windows 仅用于导入安全
    winreg = None

GIB = 1024 ** 3
TIER_THRESHOLDS_GIB = (3.5, 7.5, 10.5, 14.5)
DXGI_ADAPTER_DESC1_BYTES = 312
DXGI_ADAPTER_FLAG_SOFTWARE = 0x2
DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE = 2
DXGI_ERROR_NOT_FOUND = 0x887A0002
REG_BINARY = 3
REG_QWORD = 11

IID_IDXGIFACTORY1 = "770aae78-f26f-4dba-a829-253c83d1b387"
IID_IDXGIFACTORY6 = "c1b6694f-ff09-44a9-b03c-77900a0a1d17"
IID_IDXGIADAPTER1 = "29038f61-3839-4626-91fd-086879011a05"
_REG_CLASS_KEY = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
_REG_QW_MEMORY = "HardwareInformation.qwMemorySize"
_REG_VIRTUAL_TOKENS = (
    "microsoft basic render", "basic render driver", "basic display", "remote display",
    "indirect display", "hyper-v video", "virtual", "vmware", "vbox", "virtualbox",
    "citrix", "paravirtual", "mirage driver",
)


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", ctypes.c_uint32), ("HighPart", ctypes.c_int32)]


class DXGI_ADAPTER_DESC1(ctypes.Structure):
    """64 位 DXGI_ADAPTER_DESC1：Description(256) + 4*UINT + 3*SIZE_T + LUID(8) + Flags。"""
    _fields_ = [
        ("Description", ctypes.c_wchar * 128),
        ("VendorId", ctypes.c_uint32),
        ("DeviceId", ctypes.c_uint32),
        ("SubSysId", ctypes.c_uint32),
        ("Revision", ctypes.c_uint32),
        ("DedicatedVideoMemory", ctypes.c_size_t),
        ("DedicatedSystemMemory", ctypes.c_size_t),
        ("SharedSystemMemory", ctypes.c_size_t),
        ("AdapterLuid", _LUID),
        ("Flags", ctypes.c_uint32),
    ]


def _guid(text: str) -> _GUID:
    value = _GUID()
    ctypes.memmove(ctypes.byref(value), uuid.UUID(text).bytes_le, 16)
    return value


_IID_FACTORY1 = _guid(IID_IDXGIFACTORY1)
_IID_FACTORY6 = _guid(IID_IDXGIFACTORY6)
_IID_ADAPTER1 = _guid(IID_IDXGIADAPTER1)


def _hr_unsigned(hr: int) -> int:
    return int(hr) & 0xFFFFFFFF


def _com_call(ptr: int, index: int, restype: Any, argtypes: list[Any], *args: Any) -> Any:
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise RuntimeError("硬件探测仅支持 64 位 Python")
    obj = ctypes.c_void_p(ptr)
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    winfunc = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
    fn = winfunc(restype, ctypes.c_void_p, *argtypes)(vtable[index])
    return fn(obj, *args)


def _release(ptr: int | None) -> None:
    if ptr:
        _com_call(ptr, 2, ctypes.c_ulong, [])


def _query_interface(ptr: int, iid: _GUID) -> int | None:
    out = ctypes.c_void_p()
    hr = _com_call(ptr, 0, ctypes.c_long, [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
                   ctypes.byref(iid), ctypes.byref(out))
    return out.value if _hr_unsigned(hr) == 0 and out.value else None


def _get_desc1(adapter_ptr: int) -> DXGI_ADAPTER_DESC1:
    desc = DXGI_ADAPTER_DESC1()
    hr = _com_call(adapter_ptr, 10, ctypes.c_long, [ctypes.POINTER(DXGI_ADAPTER_DESC1)], ctypes.byref(desc))
    if _hr_unsigned(hr) != 0:
        raise OSError(0, f"IDXGIAdapter1::GetDesc1 failed: HRESULT=0x{_hr_unsigned(hr):08X}")
    return desc


def _is_software_or_basic(name: str, vendor_id: int, device_id: int, flags: int) -> bool:
    low = name.casefold()
    return bool(flags & DXGI_ADAPTER_FLAG_SOFTWARE or (vendor_id == 0x1414 and device_id == 0x8C)
                or "microsoft basic render driver" in low or "microsoft basic display adapter" in low)


def _desc_info(desc: DXGI_ADAPTER_DESC1, *, source: str, high_performance_index: int | None,
               adapter_number: int | None) -> dict[str, Any] | None:
    name = (desc.Description or "").strip()
    vendor_id, device_id = int(desc.VendorId), int(desc.DeviceId)
    flags = int(desc.Flags)
    if _is_software_or_basic(name, vendor_id, device_id, flags):
        return None
    low, high = int(desc.AdapterLuid.LowPart), int(desc.AdapterLuid.HighPart)
    luid = ((high & 0xFFFFFFFF) << 32) | low
    vram_bytes = int(desc.DedicatedVideoMemory)
    return {
        "name": name, "vendor_id": vendor_id, "device_id": device_id,
        "vram_bytes": vram_bytes, "vram_gib": round(vram_bytes / GIB, 3),
        "luid": luid, "luid_low": low, "luid_high": high, "flags": flags,
        "is_software": False, "is_basic_renderer": False, "source": source,
        "high_performance_index": high_performance_index, "adapter_number": adapter_number,
    }


def _enum_factory6(factory6: int) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[int] = set()
    index = 0
    while True:
        adapter = ctypes.c_void_p()
        hr = _com_call(factory6, 29, ctypes.c_long,
                       [ctypes.c_uint, ctypes.c_int, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
                       index, DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE, ctypes.byref(_IID_ADAPTER1), ctypes.byref(adapter))
        code = _hr_unsigned(hr)
        if code == DXGI_ERROR_NOT_FOUND:
            break
        if code != 0:
            raise OSError(0, f"IDXGIFactory6::EnumAdapterByGpuPreference failed: HRESULT=0x{code:08X}")
        try:
            info = _desc_info(_get_desc1(adapter.value), source="dxgi_factory6",
                              high_performance_index=index, adapter_number=None)
            if info is not None and info["luid"] not in seen:
                seen.add(info["luid"])
                result.append(info)
        finally:
            _release(adapter.value)
        index += 1
    return result


def _enum_factory1(factory1: int) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[int] = set()
    index = 0
    while True:
        adapter = ctypes.c_void_p()
        hr = _com_call(factory1, 12, ctypes.c_long, [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
                       index, ctypes.byref(adapter))
        code = _hr_unsigned(hr)
        if code == DXGI_ERROR_NOT_FOUND:
            break
        if code != 0:
            raise OSError(0, f"IDXGIFactory1::EnumAdapters1 failed: HRESULT=0x{code:08X}")
        try:
            info = _desc_info(_get_desc1(adapter.value), source="dxgi_factory1",
                              high_performance_index=None, adapter_number=index)
            if info is not None and info["luid"] not in seen:
                seen.add(info["luid"])
                result.append(info)
        finally:
            _release(adapter.value)
        index += 1
    result.sort(key=lambda item: item["vram_bytes"], reverse=True)
    return result


def probe_dxgi_adapters() -> list[dict[str, Any]]:
    """优先 Factory6 高性能顺序枚举；老系统退回 Factory1 并按专用显存降序。"""
    if os.name != "nt":
        raise OSError(126, "dxgi.dll 仅 Windows 可用")
    if ctypes.sizeof(ctypes.c_void_p) != 8 or ctypes.sizeof(DXGI_ADAPTER_DESC1) != DXGI_ADAPTER_DESC1_BYTES:
        raise RuntimeError("DXGI_ADAPTER_DESC1 不是 64 位 312 字节布局")
    dxgi = ctypes.WinDLL("dxgi.dll")
    create = dxgi.CreateDXGIFactory1
    create.argtypes = [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
    create.restype = ctypes.c_long
    factory1 = ctypes.c_void_p()
    hr = create(ctypes.byref(_IID_FACTORY1), ctypes.byref(factory1))
    if _hr_unsigned(hr) != 0 or not factory1.value:
        raise OSError(0, f"CreateDXGIFactory1 failed: HRESULT=0x{_hr_unsigned(hr):08X}")
    factory6 = None
    try:
        factory6 = _query_interface(factory1.value, _IID_FACTORY6)
        if factory6:
            try:
                adapters = _enum_factory6(factory6)
            except OSError:
                adapters = []
            finally:
                _release(factory6)
            if adapters:
                return adapters
        return _enum_factory1(factory1.value)
    finally:
        _release(factory1.value)


def _parse_meta_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text, 16) if text.lower().startswith("0x") else int(text, 10)
    except ValueError:
        match = re.match(r"[+-]?\d+", text)
        return int(match.group(0)) if match else None


def probe_ort_dml_devices() -> list[dict[str, Any]]:
    """只读取 ORT DML 设备的离散标记与匹配线索；不导出/传递 DirectML device_id。"""
    try:
        import onnxruntime as ort
    except Exception:
        return []
    getter = getattr(ort, "get_ep_devices", None)
    if not callable(getter):
        return []
    try:
        devices = list(getter())
    except Exception:
        return []
    result: list[dict[str, Any]] = []
    for ep in devices:
        try:
            if str(getattr(ep, "ep_name", "")) != "DmlExecutionProvider":
                continue
            metadata = getattr(getattr(ep, "device", None), "metadata", None) or {}
            get = metadata.get
            luid = _parse_meta_int(get("LUID"))
            result.append({
                "ep_name": "DmlExecutionProvider",
                "discrete": str(get("Discrete") or "") == "1",
                "luid": (luid & 0xFFFFFFFFFFFFFFFF) if luid is not None else None,
                "description": str(get("Description") or "").strip(),
                "high_performance_index": _parse_meta_int(get("DxgiHighPerformanceIndex")),
                "adapter_number": _parse_meta_int(get("DxgiAdapterNumber")),
                "reported_vram_mb": _parse_meta_int(get("DxgiVideoMemory")),
            })
        except Exception:
            continue
    return result


def _decode_qw_memory_size(value_type: int, raw: Any) -> int | None:
    if value_type == REG_QWORD:
        return int(raw) if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0 else None
    if value_type == REG_BINARY and isinstance(raw, (bytes, bytearray)) and len(raw) in (4, 8):
        return int.from_bytes(raw, "little")
    return None


def _registry_subkeys(reg: Any, parent: Any) -> list[str]:
    names: list[str] = []
    index = 0
    while True:
        try:
            name = reg.EnumKey(parent, index)
        except OSError:
            break
        index += 1
        if isinstance(name, str) and re.fullmatch(r"[0-9]{4}", name):
            names.append(name)
    return names


def _registry_query(reg: Any, key: Any, name: str) -> tuple[Any, int] | None:
    try:
        data, value_type = reg.QueryValueEx(key, name)
    except OSError:
        return None
    return data, int(value_type)


def _registry_text(reg: Any, key: Any, name: str) -> str:
    item = _registry_query(reg, key, name)
    return item[0].strip() if item and isinstance(item[0], str) else ""


def _is_virtual_registry_adapter(name: str, provider: str, matching: str) -> bool:
    text = " ".join((name, provider, matching)).casefold()
    return bool(re.match(r"^(?:root|swd|display)\\", matching, re.I) or any(token in text for token in _REG_VIRTUAL_TOKENS))


def probe_registry_adapters(winreg_module: Any = None) -> list[dict[str, Any]]:
    """Error 126 兜底：只读四位数字驱动子键，不访问其他注册表树。"""
    reg = winreg_module if winreg_module is not None else winreg
    if reg is None:
        return []
    try:
        class_key = reg.OpenKey(reg.HKEY_LOCAL_MACHINE, _REG_CLASS_KEY, 0, reg.KEY_READ)
    except OSError:
        return []
    result: list[dict[str, Any]] = []
    try:
        for subkey_name in _registry_subkeys(reg, class_key):
            try:
                key = reg.OpenKey(class_key, subkey_name, 0, reg.KEY_READ)
            except OSError:
                continue
            try:
                value = _registry_query(reg, key, _REG_QW_MEMORY)
                if value is None:
                    continue
                vram_bytes = _decode_qw_memory_size(value[1], value[0])
                if not vram_bytes or vram_bytes <= 0:
                    continue
                driver = _registry_text(reg, key, "DriverDesc")
                adapter_string = _registry_text(reg, key, "HardwareInformation.AdapterString")
                provider = _registry_text(reg, key, "ProviderName")
                matching = _registry_text(reg, key, "MatchingDeviceId")
                name = driver or adapter_string or f"Registry adapter {subkey_name}"
                if _is_virtual_registry_adapter(name, provider, matching):
                    continue
                ven = re.search(r"VEN_([0-9A-Fa-f]{4})", matching)
                dev = re.search(r"DEV_([0-9A-Fa-f]{4})", matching)
                result.append({
                    "name": name, "vendor_id": int(ven.group(1), 16) if ven else None,
                    "device_id": int(dev.group(1), 16) if dev else None,
                    "vram_bytes": int(vram_bytes), "vram_gib": round(vram_bytes / GIB, 3),
                    "luid": None, "luid_low": None, "luid_high": None, "flags": 0,
                    "is_software": False, "is_basic_renderer": False, "source": "registry",
                    "high_performance_index": None, "adapter_number": None,
                    "subkey": subkey_name, "matching_device_id": matching,
                })
            finally:
                reg.CloseKey(key)
    finally:
        reg.CloseKey(class_key)
    result.sort(key=lambda item: item["vram_bytes"], reverse=True)
    return result


def _norm_name(name: Any) -> str:
    return " ".join(str(name or "").split()).casefold()


def _match_ort_devices(adapter: dict[str, Any], ort_devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    a_luid = adapter.get("luid")
    a_hp = adapter.get("high_performance_index")
    a_num = adapter.get("adapter_number")
    a_name = _norm_name(adapter.get("name"))
    matches: list[dict[str, Any]] = []
    for device in ort_devices:
        d_luid = device.get("luid")
        if a_luid is not None and d_luid is not None:
            if int(a_luid) == int(d_luid):
                matches.append(device)
            continue
        if a_hp is not None and device.get("high_performance_index") is not None:
            matched = int(a_hp) == int(device["high_performance_index"])
        elif a_num is not None and device.get("adapter_number") is not None:
            matched = int(a_num) == int(device["adapter_number"])
        elif a_name and device.get("description"):
            matched = _norm_name(device.get("description")) == a_name
        else:
            matched = False
        if matched:
            matches.append(device)
    return matches


def cross_verify_adapter(adapter: dict[str, Any], ort_devices: list[dict[str, Any]],
                         manual_override: bool | None = None) -> dict[str, Any]:
    """结合 DXGI 适配器特征与 ORT Discrete=1 交叉核验，无法确认时保守降为档 0。"""
    software = (bool(adapter.get("is_software")) or bool(int(adapter.get("flags") or 0) & DXGI_ADAPTER_FLAG_SOFTWARE)
                or (adapter.get("vendor_id") == 0x1414 and adapter.get("device_id") == 0x8C)
                or _is_software_or_basic(str(adapter.get("name") or ""), int(adapter.get("vendor_id") or 0),
                                         int(adapter.get("device_id") or 0), int(adapter.get("flags") or 0)))
    base = {"status": "software", "is_discrete": False, "is_integrated": False,
            "confirmed_by": "none", "matched_ort_devices": []}
    if software:
        return base
    if manual_override is not None:
        return {"status": "discrete" if manual_override else "not_discrete",
                "is_discrete": bool(manual_override), "is_integrated": False,
                "confirmed_by": "manual", "matched_ort_devices": []}
    matched = _match_ort_devices(adapter, ort_devices)
    if not matched:
        return {**base, "status": "unconfirmed"}
    flags = {bool(device.get("discrete")) for device in matched}
    if flags == {True}:
        return {"status": "discrete", "is_discrete": True, "is_integrated": False,
                "confirmed_by": "onnxruntime:Discrete=1", "matched_ort_devices": matched}
    if flags == {False}:
        return {"status": "integrated", "is_discrete": False, "is_integrated": True,
                "confirmed_by": "onnxruntime:Discrete!=1", "matched_ort_devices": matched}
    return {**base, "status": "unconfirmed", "matched_ort_devices": matched}


def recommend_tier(vram_gib: float, *, is_discrete: bool, game_coexist: bool = False) -> int:
    """按真实驱动上报专用显存划分 0..4 档，阈值左闭右开且覆盖到无限大。"""
    vram = max(0.0, float(vram_gib))
    if not is_discrete or vram < TIER_THRESHOLDS_GIB[0]:
        return 0
    if game_coexist or vram < TIER_THRESHOLDS_GIB[1]:
        return 1
    if vram < TIER_THRESHOLDS_GIB[2]:
        return 2
    if vram < TIER_THRESHOLDS_GIB[3]:
        return 3
    return 4


def _is_gtx16(name: str) -> bool:
    return re.search(r"\bgtx\s*16[56]0\b", str(name or ""), re.I) is not None


def _is_pascal(name: str, vendor_id: int | None) -> bool:
    if vendor_id is not None and int(vendor_id) != 0x10DE:
        return False
    text = str(name or "")
    return bool(re.search(r"\bpascal\b|\bgtx\s*10[0-9]0\b|\btitan\s*xp?\b", text, re.I))


def _normalize_cc(value: Any) -> tuple[int, int] | None:
    if isinstance(value, (tuple, list)) and len(value) == 2:
        if all(isinstance(item, int) and not isinstance(item, bool) for item in value):
            return int(value[0]), int(value[1])
    return None


def build_recommendation(vram_gib: float, *, is_discrete: bool, game_coexist: bool = False,
                         adapter_name: str = "", vendor_id: int | None = None,
                         compute_capability: Any = None, manual_override: bool = False) -> dict[str, Any]:
    vram = max(0.0, float(vram_gib))
    gtx16 = bool(is_discrete) and _is_gtx16(adapter_name)
    tier = recommend_tier(vram, is_discrete=is_discrete, game_coexist=game_coexist)
    if gtx16 and tier > 1:
        tier = 1
    pascal = bool(is_discrete) and _is_pascal(adapter_name, vendor_id)
    cc = _normalize_cc(compute_capability)
    paddle_allowed = cc is not None and cc >= (7, 0) and not pascal
    notes: list[str] = []
    if not is_discrete:
        notes.append("未确认独立显卡或为核显/集成显卡，保守归入档 0。")
    if manual_override:
        notes.append("独显身份由手动覆盖确认。")
    if tier <= 1:
        notes.append("强制禁用本地视觉模型，视觉辨识走云端免费视觉池。")
    if tier == 0:
        ocr = {"mode": "cpu", "threads": "auto", "priority": "normal", "summary": "纯 CPU 离线 OCR"}
        recommended: dict[str, Any] | None = None
        alternatives: list[dict[str, Any]] = []
    elif tier == 1:
        ocr = {"mode": "cpu", "threads": "limited", "priority": "low",
               "summary": "低优先级 CPU 限线程文字识别"}
        recommended = None
        alternatives = []
    elif tier == 2:
        ocr = {"mode": "auto", "threads": "auto", "priority": "normal",
               "summary": "沿用既有 OCR 自动选择；DirectML device_id 只由 ORT 决定"}
        recommended = {"model": "Qwen3.5-4B", "quant": "Q4_K_M", "approx_vram": "约 3.41 GB（含视觉投影）"}
        alternatives = []
    elif tier == 3:
        ocr = {"mode": "auto", "threads": "auto", "priority": "normal",
               "summary": "沿用既有 OCR 自动选择；DirectML device_id 只由 ORT 决定"}
        recommended = {"model": "Qwen3.5-9B", "quant": "Q4_K_M", "approx_vram": "约 6.6–7.0 GB"}
        alternatives = [{"model": "Gemma 4", "note": "备选；需 llama.cpp >= b9493；不默认推荐 Unsloth 版 Gemma 4 视觉投影"}]
        notes.append("备选 Gemma 4 需 llama.cpp >= b9493；不默认推荐 Unsloth 版 Gemma 4 视觉投影。")
    else:
        ocr = {"mode": "auto", "threads": "auto", "priority": "normal",
               "summary": "沿用既有 OCR 自动选择；DirectML device_id 只由 ORT 决定"}
        recommended = {"model": "Qwen3.5-9B", "quant": "Q6_K", "approx_vram": "约 9 GB 级，按实际量化文件校验"}
        alternatives = [{"model": "Gemma 4 12B", "note": "与 Qwen3.5-9B Q6_K 二选一；需按实际量化文件与 llama.cpp 版本核验"}]
    if pascal:
        notes.append("Pascal（CC 6.1）老卡不满足 PaddleOCR-VL-1.8 的 CC >= 7.0 门槛，已明确排除。")
        if tier == 2:
            notes.append("帕斯卡老卡优先 CUDA 12，失败回退 Vulkan。")
    if gtx16:
        notes.append("GTX 1650/1660 系列为 Turing CC 7.5，无 RT/Tensor，不支持 BF16；避开未量化 FP16，仅用低比特量化权重。")
    if cc is None:
        notes.append("DXGI 不含计算能力字段，NVIDIA 计算能力未知；按保守策略不推荐 PaddleOCR-VL-1.8（需 CC >= 7.0）。")
    elif cc < (7, 0) and not pascal:
        notes.append("计算能力低于 7.0，不推荐 PaddleOCR-VL-1.8。")
    return {
        "tier": tier, "tier_label": f"档 {tier}", "vram_gib": round(vram, 3),
        "is_discrete": bool(is_discrete), "game_coexist": bool(game_coexist),
        "ocr": ocr, "local_vision_allowed": tier >= 2,
        "vision_source": "local" if tier >= 2 else "cloud_free_pool",
        "recommended": recommended, "alternatives": alternatives,
        "paddleocr_vl_allowed": bool(paddle_allowed), "paddleocr_vl_recommended": False,
        "compute_capability": list(cc) if cc is not None else None, "notes": notes,
    }


def detect_hardware_profile(*, game_coexist: bool = False, manual_discrete: bool | None = None,
                            compute_capability: Any = None) -> dict[str, Any]:
    source = "dxgi"
    error: str | None = None
    adapters: list[dict[str, Any]] = []
    try:
        adapters = probe_dxgi_adapters()
        if not adapters:
            raise OSError("DXGI 未返回可用硬件适配器")
    except (OSError, RuntimeError) as exc:
        error = str(exc)
        adapters = probe_registry_adapters()
        source = "registry_fallback" if adapters else "none"
    adapter = adapters[0] if adapters else None
    ort_devices = probe_ort_dml_devices()
    if adapter is None:
        verification = {"status": "no_adapter", "is_discrete": False, "is_integrated": False,
                        "confirmed_by": "none", "matched_ort_devices": []}
        vram_bytes, vram_gib = 0, 0.0
    else:
        verification = cross_verify_adapter(adapter, ort_devices, manual_override=manual_discrete)
        vram_bytes = int(adapter.get("vram_bytes") or 0)
        vram_gib = vram_bytes / GIB
    is_discrete = bool(verification.get("is_discrete"))
    recommendation = build_recommendation(
        vram_gib, is_discrete=is_discrete, game_coexist=game_coexist,
        adapter_name=str(adapter.get("name") or "") if adapter else "",
        vendor_id=adapter.get("vendor_id") if adapter else None,
        compute_capability=compute_capability, manual_override=manual_discrete is True,
    )
    if error:
        recommendation["notes"].insert(0, f"DXGI 探测失败（{error}）；已使用注册表专用显存兜底，独显资格仍须 ORT Discrete=1 交叉核验。")
    if adapter is None:
        recommendation["notes"].insert(0, "未探测到可用 GPU，按档 0 保守处理。")
    return {
        "source": source, "error": error, "adapter": adapter, "adapters": adapters,
        "adapter_luid": adapter.get("luid") if adapter else None,
        "vram_bytes": vram_bytes, "vram_gib": round(vram_gib, 3),
        "is_discrete": is_discrete, "is_integrated": bool(verification.get("is_integrated")),
        "verification": verification, "ort_devices": ort_devices,
        "tier": recommendation["tier"], "recommendation": recommendation,
    }


HARDWARE_PREFS_FILENAME = "hardware.local.json"


def load_hardware_preferences(data_dir: Any) -> dict[str, Any]:
    path = Path(data_dir) / HARDWARE_PREFS_FILENAME
    prefs: dict[str, Any] = {"manual_tier": None, "game_coexist": False}
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return prefs
    if not isinstance(raw, dict):
        return prefs
    tier = raw.get("manual_tier")
    if isinstance(tier, int) and not isinstance(tier, bool) and 0 <= tier <= 4:
        prefs["manual_tier"] = tier
    prefs["game_coexist"] = raw.get("game_coexist") is True
    return prefs


def save_hardware_preferences(data_dir: Any, preferences: dict[str, Any]) -> dict[str, Any]:
    tier = preferences.get("manual_tier")
    if tier is not None and (isinstance(tier, bool) or not isinstance(tier, int) or not 0 <= tier <= 4):
        raise ValueError("手动档位须为自动或 0 到 4 档")
    clean = {"manual_tier": tier, "game_coexist": preferences.get("game_coexist") is True}
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / HARDWARE_PREFS_FILENAME
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return clean


def effective_hardware_state(profile: dict[str, Any], preferences: dict[str, Any]) -> dict[str, Any]:
    auto_tier = int(profile.get("tier") or 0)
    manual_tier = preferences.get("manual_tier")
    game_coexist = preferences.get("game_coexist") is True
    effective_tier = int(manual_tier) if isinstance(manual_tier, int) and not isinstance(manual_tier, bool) else auto_tier
    allow = effective_tier >= 2 and not game_coexist
    if game_coexist:
        reason = f"当前生效档位为档 {effective_tier} 且已开启游戏共存，已强制拦截本地视觉模型，防止显存爆满死机。"
    elif effective_tier <= 0:
        reason = "当前生效档位为档 0（核显/低显存/未确认独显），已强制拦截本地视觉模型，防止显存爆满死机。"
    elif effective_tier == 1:
        reason = "当前生效档位为档 1（4–6 GB 独显或低显存策略），已强制拦截本地视觉模型，防止显存爆满死机。"
    else:
        reason = ""
    return {
        "auto_tier": auto_tier, "manual_tier": manual_tier if manual_tier is not None else None,
        "effective_tier": effective_tier, "game_coexist": game_coexist,
        "allow_local_vlm": bool(allow), "local_vlm_block_reason": reason,
    }


PDH_FMT_LARGE = 0x00000100
PDH_MORE_DATA = 0x800007D2


class PDH_COUNTER_INFO_W(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_uint32), ("dwType", ctypes.c_uint32),
                ("CVersion", ctypes.c_uint32), ("CStatus", ctypes.c_uint32),
                ("lScale", ctypes.c_long), ("lDefaultScale", ctypes.c_long),
                ("dwUserData", ctypes.c_void_p), ("dwQueryUserData", ctypes.c_void_p),
                ("szFullPath", ctypes.c_wchar_p)]


class PDH_FMT_COUNTERVALUE_LARGE(ctypes.Structure):
    _fields_ = [("CStatus", ctypes.c_uint32), ("large", ctypes.c_longlong)]


class PDH_RAW_COUNTER(ctypes.Structure):
    _fields_ = [("CStatus", ctypes.c_uint32), ("TimeStamp", ctypes.c_uint64),
                ("FirstValue", ctypes.c_longlong), ("SecondValue", ctypes.c_longlong),
                ("MultiCount", ctypes.c_uint32)]


def _pdh_unsigned(status: int) -> int:
    return int(status) & 0xFFFFFFFF


def _load_pdh() -> Any | None:
    if os.name != "nt" or ctypes.sizeof(ctypes.c_void_p) != 8:
        return None
    try:
        pdh = ctypes.WinDLL("pdh.dll")
    except OSError:
        return None
    pdh.PdhOpenQueryW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    pdh.PdhOpenQueryW.restype = ctypes.c_long
    pdh.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p,
                                          ctypes.POINTER(ctypes.c_void_p)]
    pdh.PdhAddEnglishCounterW.restype = ctypes.c_long
    pdh.PdhGetCounterInfoW.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.POINTER(ctypes.c_uint32),
                                       ctypes.c_void_p]
    pdh.PdhGetCounterInfoW.restype = ctypes.c_long
    pdh.PdhExpandWildCardPathW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p,
                                           ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32]
    pdh.PdhExpandWildCardPathW.restype = ctypes.c_long
    pdh.PdhAddCounterW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p,
                                   ctypes.POINTER(ctypes.c_void_p)]
    pdh.PdhAddCounterW.restype = ctypes.c_long
    pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
    pdh.PdhCollectQueryData.restype = ctypes.c_long
    pdh.PdhGetFormattedCounterValue.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                                ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    pdh.PdhGetFormattedCounterValue.restype = ctypes.c_long
    pdh.PdhGetRawCounterValue.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    pdh.PdhGetRawCounterValue.restype = ctypes.c_long
    pdh.PdhRemoveCounter.argtypes = [ctypes.c_void_p]
    pdh.PdhRemoveCounter.restype = ctypes.c_long
    pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
    pdh.PdhCloseQuery.restype = ctypes.c_long
    return pdh


def _pdh_counter_info_path(pdh: Any, counter: ctypes.c_void_p) -> str:
    size = ctypes.c_uint32(0)
    status = pdh.PdhGetCounterInfoW(counter, 0, ctypes.byref(size), None)
    if _pdh_unsigned(status) != PDH_MORE_DATA or size.value <= 0:
        return ""
    buffer = (ctypes.c_byte * size.value)()
    status = pdh.PdhGetCounterInfoW(counter, 0, ctypes.byref(size), ctypes.byref(buffer))
    if _pdh_unsigned(status) != 0:
        return ""
    info = ctypes.cast(buffer, ctypes.POINTER(PDH_COUNTER_INFO_W)).contents
    return str(info.szFullPath or "")


def _pdh_expand_wildcard(pdh: Any, wildcard: str) -> list[str]:
    length = ctypes.c_uint32(0)
    status = pdh.PdhExpandWildCardPathW(None, wildcard, None, ctypes.byref(length), 0)
    if _pdh_unsigned(status) != PDH_MORE_DATA or length.value <= 0:
        return []
    buffer = (ctypes.c_wchar * length.value)()
    status = pdh.PdhExpandWildCardPathW(None, wildcard, ctypes.cast(buffer, ctypes.c_void_p),
                                        ctypes.byref(length), 0)
    if _pdh_unsigned(status) != 0:
        return []
    text = ctypes.wstring_at(ctypes.addressof(buffer), length.value)
    return [item for item in text.split("\x00") if item]


def _pdh_instance_name(path: str) -> str:
    if "(" not in path or ")" not in path:
        return ""
    return path.split("(", 1)[1].rsplit(")", 1)[0]


def _pdh_sample(wildcard: str, *, instance_filter: Any = None, sleep_sec: float = 0.04) -> dict[str, Any]:
    result: dict[str, Any] = {"available": False, "status": "unavailable", "total_bytes": 0,
                              "instances": [], "reason": "", "counter_path": "", "luid": None}
    pdh = _load_pdh()
    if pdh is None:
        result["reason"] = "Windows PDH 不可用"
        return result
    probe_query = ctypes.c_void_p()
    status = pdh.PdhOpenQueryW(None, None, ctypes.byref(probe_query))
    if _pdh_unsigned(status) != 0 or not probe_query.value:
        result["reason"] = f"PdhOpenQueryW 失败: 0x{_pdh_unsigned(status):08X}"
        return result
    try:
        english_counter = ctypes.c_void_p()
        status = pdh.PdhAddEnglishCounterW(probe_query, wildcard, None, ctypes.byref(english_counter))
        if _pdh_unsigned(status) != 0:
            result["reason"] = f"计数器对象不可用: 0x{_pdh_unsigned(status):08X}"
            return result
        result["counter_path"] = _pdh_counter_info_path(pdh, english_counter)
        expanded = _pdh_expand_wildcard(pdh, wildcard)
    finally:
        if probe_query.value:
            pdh.PdhCloseQuery(probe_query)
    result["available"] = True
    result["status"] = "zero_instances"
    if not expanded:
        return result
    selected: list[tuple[str, str]] = []
    for path in expanded:
        name = _pdh_instance_name(path)
        if instance_filter is not None and not instance_filter(name):
            continue
        selected.append((name, path))
    if not selected:
        return result
    data_query = ctypes.c_void_p()
    status = pdh.PdhOpenQueryW(None, None, ctypes.byref(data_query))
    if _pdh_unsigned(status) != 0 or not data_query.value:
        result["reason"] = f"PdhOpenQueryW 失败: 0x{_pdh_unsigned(status):08X}"
        return result
    handles: list[ctypes.c_void_p] = []
    try:
        for name, path in selected:
            counter = ctypes.c_void_p()
            status = pdh.PdhAddCounterW(data_query, path, None, ctypes.byref(counter))
            if _pdh_unsigned(status) == 0:
                handles.append(counter)
        if not handles:
            result["reason"] = "逐项 PdhAddCounterW 均失败"
            return result
        for _ in range(2):
            status = pdh.PdhCollectQueryData(data_query)
            if _pdh_unsigned(status) != 0:
                result["reason"] = f"PdhCollectQueryData 失败: 0x{_pdh_unsigned(status):08X}"
                return result
            if sleep_sec > 0:
                import time as _time
                _time.sleep(sleep_sec)
        total = 0
        for (name, _path), counter in zip(selected, handles):
            value = PDH_FMT_COUNTERVALUE_LARGE()
            status = pdh.PdhGetFormattedCounterValue(counter, PDH_FMT_LARGE, None, ctypes.byref(value))
            if _pdh_unsigned(status) != 0 or int(value.CStatus) not in (0, 1):
                continue
            bytes_used = max(0, int(value.large))
            if bytes_used == 0x7FFFFFFF:
                # 部分 Windows GPU 计数器在格式化路径饱和到 INT32_MAX，回读 64 位原始值避免少报。
                raw = PDH_RAW_COUNTER()
                raw_status = pdh.PdhGetRawCounterValue(counter, None, ctypes.byref(raw))
                if _pdh_unsigned(raw_status) == 0 and int(raw.CStatus) in (0, 1):
                    bytes_used = max(bytes_used, int(raw.FirstValue), int(raw.SecondValue))
            total += bytes_used
            result["instances"].append({"instance": name, "bytes": bytes_used})
        result["total_bytes"] = total
        result["status"] = "ok" if result["instances"] else "no_valid_data"
        if result["status"] != "ok":
            result["reason"] = "PDH 未返回有效实例值"
        return result
    finally:
        for counter in handles:
            pdh.PdhRemoveCounter(counter)
        if data_query.value:
            pdh.PdhCloseQuery(data_query)


def _format_gpu_luid(luid: int) -> str:
    value = int(luid) & 0xFFFFFFFFFFFFFFFF
    low = value & 0xFFFFFFFF
    high = (value >> 32) & 0xFFFFFFFF
    return f"luid_0x{high:08x}_0x{low:08x}"


def sample_gpu_process_dedicated_usage(pid: int, adapter_luid: int | None = None) -> dict[str, Any]:
    pid = int(pid)
    luid_token = _format_gpu_luid(int(adapter_luid)) if adapter_luid is not None else ""
    def matches(instance: str) -> bool:
        low = instance.lower()
        pid_match = low.startswith(f"pid_{pid}_") or low == f"pid_{pid}"
        return pid_match and (not luid_token or luid_token in low)
    result = _pdh_sample(r"\GPU Process Memory(*)\Dedicated Usage", instance_filter=matches)
    result["pid"] = pid
    result["luid"] = int(adapter_luid) if adapter_luid is not None else None
    result["luid_token"] = luid_token
    return result


def sample_gpu_adapter_dedicated_usage() -> dict[str, Any]:
    return _pdh_sample(r"\GPU Adapter Memory(*)\Dedicated Usage")
