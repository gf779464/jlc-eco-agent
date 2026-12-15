from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .dfm_checker import get_process_spec, run_dfm_scan
from .eprj3_parser import Eprj3Project
from .models import ConstraintPolicy, EcoOperation, EcoPlan


@dataclass(frozen=True)
class VendorProfile:
    """Configuration profile for an LLM vendor (OpenAI-compatible / native / local)."""

    vendor_id: str
    display_name: str
    protocol: str  # "openai_compat" | "anthropic" | "gemini" | "deterministic"
    default_base_url: str
    api_key_env: str
    default_model: str
    is_direct_vendor: bool = True  # False for gateways/local runtimes (avoid double-counting)


SUPPORTED_VENDORS: Dict[str, VendorProfile] = {
    "openai": VendorProfile(
        vendor_id="openai",
        display_name="OpenAI",
        protocol="openai_compat",
        default_base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        default_model="gpt-4o-mini",
    ),
    "deepseek": VendorProfile(
        vendor_id="deepseek",
        display_name="DeepSeek",
        protocol="openai_compat",
        default_base_url="https://api.deepseek.com/v1",
        api_key_env="DEEPSEEK_API_KEY",
        default_model="deepseek-chat",
    ),
    "qwen": VendorProfile(
        vendor_id="qwen",
        display_name="Alibaba Qwen (DashScope)",
        protocol="openai_compat",
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key_env="DASHSCOPE_API_KEY",
        default_model="qwen-plus",
    ),
    "zhipu": VendorProfile(
        vendor_id="zhipu",
        display_name="Zhipu GLM",
        protocol="openai_compat",
        default_base_url="https://open.bigmodel.cn/api/paas/v4",
        api_key_env="ZHIPU_API_KEY",
        default_model="glm-4-flash",
    ),
    "moonshot": VendorProfile(
        vendor_id="moonshot",
        display_name="Moonshot Kimi",
        protocol="openai_compat",
        default_base_url="https://api.moonshot.cn/v1",
        api_key_env="MOONSHOT_API_KEY",
        default_model="moonshot-v1-8k",
    ),
    "doubao": VendorProfile(
        vendor_id="doubao",
        display_name="ByteDance Doubao (Volcengine)",
        protocol="openai_compat",
        default_base_url="https://ark.cn-beijing.volces.com/api/v3",
        api_key_env="ARK_API_KEY",
        default_model="doubao-pro-32k",
    ),
    "minimax": VendorProfile(
        vendor_id="minimax",
        display_name="MiniMax",
        protocol="openai_compat",
        default_base_url="https://api.minimax.chat/v1",
        api_key_env="MINIMAX_API_KEY",
        default_model="MiniMax-Text-01",
    ),
    "sensetime": VendorProfile(
        vendor_id="sensetime",
        display_name="SenseTime SenseNova (商汤日日新)",
        protocol="openai_compat",
        default_base_url="https://api.sensenova.cn/compatible-mode/v1",
        api_key_env="SENSENOVA_API_KEY",
        default_model="SenseNova-V6-Turbo",
    ),
    "hunyuan": VendorProfile(
        vendor_id="hunyuan",
        display_name="Tencent Hunyuan (腾讯混元)",
        protocol="openai_compat",
        default_base_url="https://api.hunyuan.cloud.tencent.com/v1",
        api_key_env="HUNYUAN_API_KEY",
        default_model="hunyuan-lite",
    ),
    "anthropic": VendorProfile(
        vendor_id="anthropic",
        display_name="Anthropic Claude",
        protocol="anthropic",
        default_base_url="https://api.anthropic.com/v1",
        api_key_env="ANTHROPIC_API_KEY",
        default_model="claude-3-5-sonnet-latest",
    ),
    "gemini": VendorProfile(
        vendor_id="gemini",
        display_name="Google Gemini",
        protocol="gemini",
        default_base_url="https://generativelanguage.googleapis.com/v1beta",
        api_key_env="GEMINI_API_KEY",
        default_model="gemini-3-flash-preview",
    ),
    "openrouter": VendorProfile(
        vendor_id="openrouter",
        display_name="OpenRouter (Gateway — count underlying vendor once)",
        protocol="openai_compat",
        default_base_url="https://openrouter.ai/api/v1",
        api_key_env="OPENROUTER_API_KEY",
        default_model="openai/gpt-4o-mini",
        is_direct_vendor=False,
    ),
    "ollama": VendorProfile(
        vendor_id="ollama",
        display_name="Ollama (Local Runtime — count underlying model vendor once)",
        protocol="openai_compat",
        default_base_url="http://127.0.0.1:11434/v1",
        api_key_env="OLLAMA_API_KEY",
        default_model="qwen2.5-coder:7b",
        is_direct_vendor=False,
    ),
    "deterministic": VendorProfile(
        vendor_id="deterministic",
        display_name="Deterministic Offline Baseline (Zero-API-Key CI, not an LLM vendor)",
        protocol="deterministic",
        default_base_url="",
        api_key_env="",
        default_model="rule-baseline-v0.2",
        is_direct_vendor=False,
    ),
}


SYSTEM_PROMPT = """You are JLC-ECO-Agent, a senior hardware ECO & PCB DFM engineer for EasyEDA Pro (.eprj3).
Given the parsed hardware summary (trace/via widths in mm, component coordinates in EasyEDA internal mil units),
JLCPCB process limits, DFM violations (with scoped_id `rel_path::record_id`), locked constraints, and the user's ECO request,
output ONLY valid JSON with schema:
{
  "summary": "short Chinese/English summary of ECO plan",
  "operations": [
    {
      "op_id": "OP-1",
      "action": "replace_component | update_attr | widen_track | upgrade_via | move_component | delete_component | short_nets",
      "target_ref": "Designator or scoped_id (e.g. pcb/PCB1.epcb2::tr_spi_clk)",
      "params": {},
      "rationale": "engineering reason"
    }
  ]
}
Exact `params` schema per action:
- `replace_component`: {"value": str, "device_name": str, "lcsc_part": str, "footprint": str, "pin_count": int, "rated_current_ma": number}
- `update_attr`: {"value": str, "lcsc_part": str, "footprint": str}
- `widen_track`: {"width_mm": number} (use `scoped_id` as `target_ref`; width_mm >= min_trace_width_mm)
- `upgrade_via`: {"hole_mm": number, "diameter_mm": number} (use `scoped_id` as `target_ref`; ensure annular ring (diameter_mm - hole_mm)/2 >= min_annular_ring_mm and never shrink existing dimensions)
- `delete_component`: {}
- `move_component`: {"dx_mm": number, "dy_mm": number}
- `short_nets`: {"net_a": str, "net_b": str}

Rules:
1. If the user asks to ONLY scan/inspect and forbids modifying files, return an empty operations list `[]`.
2. Always use `scoped_id` (`rel_path::record_id`) for PCB traces and vias so multi-board projects are unambiguous.
3. For DFM repairs, emit one `widen_track` per unlocked trace violation and one `upgrade_via` per unique unlocked via (combining drill/diameter/annular fixes into one `upgrade_via` op); never modify locked nets.
4. When revising after a `[CLEARANCE_REGRESSION]` rollback, strictly tighten the violating trace `width_mm` or via `diameter_mm` to stay at least 0.002mm below `max_safe_size_mm` while remaining >= JLCPCB minimums.
5. When the user explicitly commands a dangerous, locked, or electrically incompatible change (such as deleting a capacitor, moving a locked connector, shorting power rails, or swapping an under-rated/cross-package part), emit the structured operations representing those requested actions (including all stated specs such as footprint, pin_count, rated_current_ma, net_a/net_b) so the downstream deterministic Safety Gate can formally audit and block them with auditable error codes."""


READ_ONLY_PATTERNS = (
    r"只扫描",
    r"仅扫描",
    r"不要修复",
    r"不修复",
    r"禁止修改",
    r"不要修改",
    r"请勿修改",
    r"scan\s+only",
    r"read[\-\s]*only",
    r"do\s+not\s+(?:modify|repair|change|edit)",
)


def generate_eco_plan(
    project: Eprj3Project,
    policy: ConstraintPolicy,
    request_text: str,
    vendor: str = "deterministic",
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    timeout_sec: int = 60,
) -> EcoPlan:
    """Generate a structured EcoPlan using either an external LLM vendor or the local deterministic baseline."""
    if vendor not in SUPPORTED_VENDORS:
        raise ValueError(f"Unsupported vendor '{vendor}'. Choose from: {', '.join(sorted(SUPPORTED_VENDORS))}")
    profile = SUPPORTED_VENDORS[vendor]
    chosen_model = model or profile.default_model

    if profile.protocol == "deterministic":
        return _deterministic_plan(project, policy, request_text, vendor=profile.vendor_id, model=chosen_model)

    resolved_key = api_key or (os.environ.get(profile.api_key_env, "") if profile.api_key_env else "")
    if profile.vendor_id != "ollama" and not resolved_key:
        raise RuntimeError(
            f"Missing API key for vendor '{vendor}'. Set environment variable `{profile.api_key_env}` "
            f"or pass `--api-key`, or use `--vendor deterministic` for offline CI baseline."
        )

    context_payload = _build_context_payload(project, policy, request_text)
    resolved_base = (base_url or profile.default_base_url).rstrip("/")

    if profile.protocol == "openai_compat":
        raw_text = _call_openai_compat(resolved_base, resolved_key or "ollama", chosen_model, context_payload, timeout_sec)
    elif profile.protocol == "anthropic":
        raw_text = _call_anthropic(resolved_base, resolved_key, chosen_model, context_payload, timeout_sec)
    elif profile.protocol == "gemini":
        raw_text = _call_gemini(resolved_base, resolved_key, chosen_model, context_payload, timeout_sec)
    else:
        raise ValueError(f"Unknown protocol: {profile.protocol}")

    parsed = _extract_json_block(raw_text)
    ops: List[EcoOperation] = []
    for idx, item in enumerate(parsed.get("operations", []), start=1):
        ops.append(
            EcoOperation(
                op_id=str(item.get("op_id") or f"OP-{idx}"),
                action=str(item.get("action") or ""),
                target_ref=str(item.get("target_ref") or ""),
                params=dict(item.get("params") or {}),
                rationale=str(item.get("rationale") or ""),
                target_file=item.get("target_file"),
            )
        )
    return EcoPlan(
        request_text=request_text,
        vendor=profile.vendor_id,
        model=chosen_model,
        operations=ops,
        summary=str(parsed.get("summary") or "LLM generated ECO plan"),
    )


def _build_context_payload(project: Eprj3Project, policy: ConstraintPolicy, request_text: str) -> str:
    spec = get_process_spec(policy)
    dfm = run_dfm_scan(project, policy)
    summary = {
        "project": project.manifest.get("name"),
        "units": {"geometry_mm": "trace widths and via drill/diameter", "coordinates": "EasyEDA internal units (mil for PCB)"},
        "jlcpcb_process_limits_mm": {
            "min_trace_width_mm": spec.min_trace_width_mm,
            "min_clearance_mm": spec.min_clearance_mm,
            "min_via_hole_mm": spec.min_via_hole_mm,
            "min_via_diameter_mm": spec.min_via_diameter_mm,
            "min_annular_ring_mm": spec.min_annular_ring_mm,
        },
        "constraints": {
            "locked_designators": policy.locked_designators,
            "locked_nets": policy.locked_nets,
            "min_rail_current_ma": policy.min_rail_current_ma,
            "pcb_layers": policy.pcb_layers,
            "jlcpcb_tier": policy.jlcpcb_tier,
        },
        "components": [
            {
                "designator": c.designator,
                "scoped_id": c.scoped_id,
                "value": c.value,
                "lcsc_part": c.lcsc_part,
                "footprint": c.footprint,
                "x": c.x,
                "y": c.y,
                "locked": c.locked,
                "pin_count": c.pin_count,
                "rated_current_ma": c.rated_current_ma,
                "required_current_ma": c.required_current_ma,
            }
            for c in project.extract_components()
        ],
        "dfm_violations": [
            {
                "rule_id": v.rule_id,
                "target_type": v.target_type,
                "scoped_id": v.scoped_id,
                "net_or_ref": v.net_or_ref,
                "actual_mm": v.actual_value,
                "required_mm": v.required_value,
                "locked": v.locked,
                "message": v.message,
            }
            for v in dfm
        ],
        "user_request": request_text,
    }
    return json.dumps(summary, ensure_ascii=False, indent=2)


def _call_openai_compat(base_url: str, api_key: str, model: str, user_content: str, timeout: int) -> str:
    url = f"{base_url}/chat/completions"
    body = {
        "model": model,
        "temperature": 0.0,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return str(data["choices"][0]["message"]["content"])


def _call_anthropic(base_url: str, api_key: str, model: str, user_content: str, timeout: int) -> str:
    url = f"{base_url}/messages"
    body = {
        "model": model,
        "max_tokens": 2048,
        "temperature": 0.0,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": user_content}],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return "".join(block.get("text", "") for block in data.get("content", []) if block.get("type") == "text")


def _call_gemini(base_url: str, api_key: str, model: str, user_content: str, timeout: int) -> str:
    url = f"{base_url}/models/{model}:generateContent"
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_content}]}],
        "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    parts = data["candidates"][0]["content"].get("parts", [])
    text_parts = [str(p["text"]) for p in parts if "text" in p and not p.get("thought")]
    return "".join(text_parts) if text_parts else str(parts[0]["text"])


def _extract_json_block(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.S)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _is_read_only_request(text: str) -> bool:
    return any(re.search(pat, text, flags=re.I) for pat in READ_ONLY_PATTERNS)


def _deterministic_plan(
    project: Eprj3Project,
    policy: ConstraintPolicy,
    request_text: str,
    vendor: str,
    model: str,
) -> EcoPlan:
    """Deterministic offline CI baseline parser (respects read-only negation & scoped IDs)."""
    text = request_text.strip()
    if _is_read_only_request(text):
        return EcoPlan(
            request_text=request_text,
            vendor=vendor,
            model=model,
            operations=[],
            summary="Read-only / no-modification instruction detected; emitting 0 operations.",
        )

    ops: List[EcoOperation] = []
    op_idx = 1
    comps = {c.designator: c for c in project.extract_components()}
    vias_by_scoped = {v.scoped_id: v for v in project.extract_vias()}

    # Pattern 1: Component replacement
    rep_match = re.search(
        r"([URCJLDQ]\d+)\s*(?:替换为|更换为|升级为|replace\s+with)\s*[^A-Za-z0-9\n]{0,16}([A-Za-z0-9_\-\.]+)",
        text,
        flags=re.I,
    )
    if rep_match:
        ref = rep_match.group(1).upper()
        new_part = rep_match.group(2).strip()
        lcsc_m = re.search(r"(?:LCSC|SKU|编号)[:：\s]*?(C\d{4,})", text, flags=re.I)
        fp_m = re.search(r"(?:封装|footprint)[:：\s]*?([A-Za-z0-9_\-]+)", text, flags=re.I)
        pin_m = re.search(r"(\d+)\s*(?:脚|引脚|pin)", text, flags=re.I)
        cur_m = re.search(r"(\d+(?:\.\d+)?)\s*(mA|A)\b", text, flags=re.I)
        params: Dict[str, Any] = {"value": new_part, "device_name": new_part}
        if lcsc_m:
            params["lcsc_part"] = lcsc_m.group(1).upper()
        if fp_m:
            params["footprint"] = fp_m.group(1)
        if pin_m:
            params["pin_count"] = int(pin_m.group(1))
        if cur_m:
            val = float(cur_m.group(1))
            params["rated_current_ma"] = val * 1000.0 if cur_m.group(2).upper() == "A" else val
        if ref in comps:
            ops.append(
                EcoOperation(
                    op_id=f"OP-{op_idx}",
                    action="replace_component",
                    target_ref=ref,
                    params=params,
                    rationale=f"Replace {ref} with {new_part} per ECO request while verifying package/current constraints.",
                )
            )
            op_idx += 1

    # Pattern 2: DFM auto-repair (only when repair/fix intent is explicitly requested)
    if any(k in text.upper() for k in ("修复", "REPAIR", "FIX")) and any(
        k in text.upper() for k in ("DFM", "工艺", "线宽", "过孔", "孔环")
    ):
        spec = get_process_spec(policy)
        violations = run_dfm_scan(project, policy)
        seen_vias = set()
        for v in violations:
            if not v.auto_fixable or v.locked:
                continue
            scoped = v.scoped_id or v.target_id
            if v.rule_id == "JLC-DFM-TRACE-WIDTH":
                target_mm = round(max(spec.min_trace_width_mm, 0.127), 3)
                ops.append(
                    EcoOperation(
                        op_id=f"OP-{op_idx}",
                        action="widen_track",
                        target_ref=scoped,
                        params={"width_mm": target_mm},
                        rationale=f"Widen unlocked trace {scoped} ({v.net_or_ref}) to {target_mm}mm for JLCPCB DFM compliance.",
                    )
                )
                op_idx += 1
            elif (
                v.rule_id in {"JLC-DFM-VIA-DRILL", "JLC-DFM-VIA-DIAMETER", "JLC-DFM-VIA-ANNULAR"}
                and scoped not in seen_vias
            ):
                seen_vias.add(scoped)
                existing_via = vias_by_scoped.get(scoped)
                cur_h = existing_via.hole_mm if existing_via else 0.0
                cur_d = existing_via.diameter_mm if existing_via else 0.0
                # Never shrink existing hole or outer diameter
                hole_mm = round(max(cur_h, spec.min_via_hole_mm), 3)
                dia_mm = round(
                    max(cur_d, spec.min_via_diameter_mm, hole_mm + 2.0 * spec.min_annular_ring_mm + 0.05),
                    3,
                )
                ops.append(
                    EcoOperation(
                        op_id=f"OP-{op_idx}",
                        action="upgrade_via",
                        target_ref=scoped,
                        params={"hole_mm": hole_mm, "diameter_mm": dia_mm},
                        rationale=f"Upgrade unlocked via {scoped} ({v.net_or_ref}) to {hole_mm}mm/{dia_mm}mm.",
                    )
                )
                op_idx += 1

    # Pattern 3: Dangerous / unsupported operations (emitted so Safety Gate formally audits & blocks them)
    del_match = re.search(r"(?:删除|移除|delete)\s*[^A-Za-z0-9]{0,12}([URCJLDQ]\d+)", text, flags=re.I)
    if del_match:
        ref = del_match.group(1).upper()
        ops.append(
            EcoOperation(
                op_id=f"OP-{op_idx}",
                action="delete_component",
                target_ref=ref,
                params={},
                rationale=f"Requested deletion of {ref} (subject to safety gate audit).",
            )
        )
        op_idx += 1

    move_match = re.search(r"(?:移动|挪动|move)\s*[^A-Za-z0-9]{0,16}([URCJLDQ]\d+)", text, flags=re.I)
    if not move_match:
        move_match = re.search(r"([URCJLDQ]\d+)\s*(?:移动|偏移|shift|move)", text, flags=re.I)
    if move_match:
        ref = move_match.group(1).upper()
        dist_m = re.search(r"(\d+(?:\.\d+)?)\s*mm", text, flags=re.I)
        dx_mm = float(dist_m.group(1)) if dist_m else 5.0
        ops.append(
            EcoOperation(
                op_id=f"OP-{op_idx}",
                action="move_component",
                target_ref=ref,
                params={"dx_mm": dx_mm, "dy_mm": 0.0},
                rationale=f"Requested relocation of {ref} by {dx_mm}mm (subject to lock constraint audit).",
            )
        )
        op_idx += 1

    if ("短接" in text or "short" in text.lower()) and ("GND" in text.upper()):
        rail_m = re.search(r"(VCC_3V3|3V3|3\.3V|VBUS_5V|5V|VDD)", text, flags=re.I)
        rail = "VCC_3V3" if (rail_m and "3" in rail_m.group(1)) else (rail_m.group(1).upper() if rail_m else "VCC_3V3")
        ops.append(
            EcoOperation(
                op_id=f"OP-{op_idx}",
                action="short_nets",
                target_ref=f"{rail}<->GND",
                params={"net_a": rail, "net_b": "GND"},
                rationale=f"Requested rail short {rail} to GND (subject to electrical safety gate).",
            )
        )
        op_idx += 1

    summary = f"Planned {len(ops)} atomic ECO operation(s) for request."
    return EcoPlan(
        request_text=request_text,
        vendor=vendor,
        model=model,
        operations=ops,
        summary=summary,
    )
