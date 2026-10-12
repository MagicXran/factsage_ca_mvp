"""新计算的脱氧初始渣换算；历史读取和结果解析不调用本模块。"""
from __future__ import annotations

import math

from ..models import CalcType, JobRequest, SlagInput

OXIDES = ("Al2O3", "SiO2", "MnO", "FeO", "CaO", "MgO")
MASS_TOLERANCE_G = 1e-6


def _total(values, label: str) -> float:
    try:
        total = math.fsum(values)
    except OverflowError as exc:
        raise ValueError(f"{label}总量过大，请等比减小质量份") from exc
    if not math.isfinite(total):
        raise ValueError(f"{label}总量必须为有限数值")
    return total


def prepare_calculation(request: JobRequest) -> JobRequest:
    """校验、深拷贝并生成实际克数；同时保留用户的原始质量份。"""
    prepared = request.model_copy(deep=True)
    if request.calc_type != CalcType.deoxidation:
        if request.slag_parts is not None:
            raise ValueError("质量份自动换算仅用于脱氧计算")
        if any(getattr(request.slag, f"{oxide}_g") for oxide in ("MnO", "FeO", "MgO")):
            raise ValueError("新增的 MnO、FeO、MgO 输入目前仅用于脱氧计算")
        return prepared

    if request.target.element not in ("Al", "Si"):
        raise ValueError("脱氧计算的目标元素须为 Al 或 Si")

    try:
        mn = float(request.steel.Mn_field.strip() or "0")
    except ValueError as exc:
        raise ValueError("钢液 Mn 必须为非负有限数值，留空表示 0") from exc
    if not math.isfinite(mn) or mn < 0:
        raise ValueError("钢液 Mn 必须为非负有限数值")
    masses = [value for key, value in request.steel.model_dump().items() if key != "Mn_field"]
    if any(not math.isfinite(value) for value in masses):
        raise ValueError("钢液组成必须为有限数值")
    steel_total = _total([*masses, mn], "钢液")
    if not math.isclose(steel_total, 100.0, rel_tol=0, abs_tol=MASS_TOLERANCE_G):
        raise ValueError(f"钢液组成合计须为 100 g（含 Mn），当前为 {steel_total:.12g} g")
    # 避免把空数量的 Mn 交给 FactSage，由其自行解释。
    prepared.steel.Mn_field = str(mn)

    if request.slag_parts is not None:
        parts = request.slag_parts.model_dump()
        total = _total(parts.values(), "渣质量份")
        if total <= 0:
            raise ValueError("渣质量份总量必须大于 0，至少一项应为正数")
        grams = {f"{oxide}_g": part / total for oxide, part in parts.items()}
        if any(part > 0 and grams[f"{oxide}_g"] == 0 for oxide, part in parts.items()):
            raise ValueError("渣组分比例差异过大，换算发生数值下溢，请检查输入")
        prepared.slag = SlagInput(**grams)

    slag_values = prepared.slag.model_dump().values()
    if any(not math.isfinite(value) for value in slag_values):
        raise ValueError("初始渣质量必须为有限数值")
    slag_total = _total(prepared.slag.model_dump().values(), "初始渣")
    if not math.isclose(slag_total, 1.0, rel_tol=0, abs_tol=MASS_TOLERANCE_G):
        raise ValueError(f"脱氧初始渣须为 1 g（钢液:渣=100:1），当前为 {slag_total:.12g} g；可使用质量份自动换算")
    return prepared
