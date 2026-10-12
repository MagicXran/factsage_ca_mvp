# -*- coding: utf-8 -*-
"""FactSage 执行服务：真实调用 EquiSage.exe / mock 模拟，带自动重试"""
from __future__ import annotations

import asyncio
import logging
import math
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

from ..config import settings
from ..models import CalculationResult, JobRequest, SlagResult, SteelResult

logger = logging.getLogger(__name__)

# 重试默认梯度（会与用户 alpha_max 去重合并）
_RETRY_STEPS = [1, 10, 100]


async def run_calculation(
    job_id: str, request: JobRequest, paths: Dict[str, Any]
) -> CalculationResult:
    """根据配置选择真实执行或 mock"""
    if settings.mock_mode:
        return await _mock_calculation(request)
    return await _real_calculation(request, paths)


# ── 真实执行 ────────────────────────────────────────────


def _run_factsage_blocking(mac_path: Path) -> int:
    """同步调用 EquiSage.exe（在线程池中执行）"""
    exe = settings.factsage_exe
    if not exe.exists():
        raise FileNotFoundError(f"找不到 EquiSage.exe: {exe}")

    cmd = [str(exe), "/EQUILIB", "/MACRO", str(mac_path)]

    startupinfo = None
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0  # SW_HIDE

    p = subprocess.Popen(
        cmd, cwd=str(settings.factsage_dir), startupinfo=startupinfo
    )
    return p.wait(timeout=settings.factsage_timeout)


def _build_retry_steps(user_max: float) -> List[float]:
    """构建重试梯度：用户值优先，仅追加更大的后备梯度。

    物理依据: ESTA 搜索范围 [0, A_MAX]，若 user_max 无解，
    更小的值是其子集，不可能有解——只向上扩展才有意义。
    """
    larger = sorted(s for s in _RETRY_STEPS if s > user_max)
    return [user_max] + larger


def _build_diagnostic(request: JobRequest, tried_limits: List[float]) -> str:
    """构建用户可读的诊断消息"""
    from .template_renderer import COMBINATION_MATRIX

    species = request.solve_species
    target = request.target.element
    matrix = COMBINATION_MATRIX.get(target, {})
    rec = matrix.get("recommended", [])

    lines = [
        f"FactSage 在所有尝试的 ESTA 区间内均未找到解。",
        f"当前组合: 求解物质={species}, 目标元素={target}",
        f"已尝试的 A_MAX 梯度: {tried_limits}",
        "",
        "建议:",
    ]
    if rec and species not in rec:
        lines.append(f"  1. 将求解物质改为: {', '.join(rec)}")
    lines.append(f"  {'2' if rec and species not in rec else '1'}. 放宽目标值（当前 {request.target.value} {request.target.unit}）")
    lines.append(f"  {'3' if rec and species not in rec else '2'}. 增大 alpha_max（当前 {request.alpha_max}）")
    return "\n".join(lines)


async def _real_calculation(
    request: JobRequest, paths: Dict[str, Any]
) -> CalculationResult:
    from .result_parser import NoSolutionError, parse_result_xml, validate_slag_reactants
    from .template_renderer import re_render_equi_alpha_max

    loop = asyncio.get_event_loop()
    retry_steps = _build_retry_steps(request.alpha_max)
    tried: List[float] = []

    for i, a_max in enumerate(retry_steps):
        # 首次运行：模板已用用户的 alpha_max 渲染好，无需覆写
        if i > 0:
            re_render_equi_alpha_max(paths["equi_path"], a_max)
        tried.append(a_max)

        logger.info("尝试 A_MAX=%.1f ...", a_max)
        rc = await loop.run_in_executor(
            None, _run_factsage_blocking, paths["mac_path"]
        )
        if rc != 0:
            raise RuntimeError(f"FactSage 退出码: {rc}")

        xml_path: Path = paths["out_dir"] / "result.xml"
        if not xml_path.exists():
            raise FileNotFoundError(f"FactSage 输出未找到: {xml_path}")

        try:
            result = parse_result_xml(xml_path, solve_species=request.solve_species)
            if any(getattr(request.slag, f"{oxide}_g") > 0 for oxide in ("MnO", "FeO", "MgO")):
                validate_slag_reactants(xml_path, request.slag)
                # 添加反应物后仍须达到原钢液目标，防止目标约束在引擎中丢失。
                actual = getattr(result.steel, request.target.element + "_wtpct")
                expected = request.target.value / 1e4 if request.target.unit.lower().strip() == "ppm" else request.target.value
                if not math.isclose(actual, expected, rel_tol=1e-3, abs_tol=1e-4):
                    raise ValueError(f"扩展渣计算未达到钢液 {request.target.element} 目标：实际 {actual} wt%，目标 {expected} wt%")
            _apply_material_amount(result, request)
            return result
        except NoSolutionError:
            logger.warning("A_MAX=%.1f 无解，继续重试...", a_max)
            continue

    # 所有梯度都失败 → 诊断
    raise RuntimeError(_build_diagnostic(request, tried))


# ── Mock 模拟 ─────────────────────────────────────────────


async def _mock_calculation(request: JobRequest) -> CalculationResult:
    """基于输入参数生成合理的模拟结果（确定性，同输入=同输出）"""
    await asyncio.sleep(settings.mock_delay)

    total_steel_g = (
        request.steel.Fe_g
        + request.steel.Si_g
        + request.steel.Al_g
        + request.steel.O_g
        + request.steel.S_g
    )
    slag_total_g = sum(request.slag.model_dump().values())
    if request.calc_type.value == "deoxidation":
        total_steel_g += float(request.steel.Mn_field.strip() or "0")
    T_K = request.conditions.T_C + 273.15

    if request.target.element == "Al":
        result = _mock_deoxidation(request, total_steel_g, slag_total_g, T_K)
    elif request.target.element == "Si":
        result = _mock_deox_si(request, total_steel_g, slag_total_g, T_K)
    else:
        result = _mock_desulfurization(request, total_steel_g, slag_total_g, T_K)

    if request.calc_type.value == "deoxidation":
        # 仅用于界面/流程联调：六组分都参与质量核算，不模拟真实还原平衡。
        from .slag_conversion import OXIDES
        masses = {oxide: getattr(request.slag, f"{oxide}_g") for oxide in OXIDES}
        product = "Al2O3" if request.target.element == "Al" else "SiO2"
        masses[product] += result.alpha_g * (0.6 if product == "Al2O3" else 0.5)
        total = sum(masses.values())
        result.slag = SlagResult(
            **{f"{oxide}_wtpct": round(mass / total * 100, 2) for oxide, mass in masses.items()},
            total_g=round(total, 2),
        )
        result.steel.Mn_wtpct = round(float(request.steel.Mn_field.strip() or "0") / total_steel_g * 100, 4)

    # 工业物料用量换算
    _apply_material_amount(result, request)
    return result


def _apply_material_amount(result: CalculationResult, request: JobRequest) -> None:
    """根据 material_id 和 purity 换算工业物料用量"""
    if request.material_id and request.purity:
        result.material_id = request.material_id
        result.purity = request.purity
        result.material_amount_g = round(
            result.alpha_g / (request.purity / 100.0), 4
        )
        # 物料名称从配置中获取
        from .template_renderer import load_industrial_materials
        materials = load_industrial_materials()
        mat = materials.get(request.material_id)
        if mat:
            result.material_name = mat["name"]


def _mock_deoxidation(
    req: JobRequest, steel_g: float, slag_g: float, T_K: float
) -> CalculationResult:
    alpha = round(req.steel.O_g * 62.5 + 0.002, 4)
    o_ppm = round(max(1, req.steel.O_g * 1e4 * 0.28), 1)
    return CalculationResult(
        alpha_g=alpha,
        solve_species=req.solve_species,
        T_K=T_K,
        P_atm=req.conditions.P_atm,
        steel=SteelResult(
            Fe_wtpct=round(req.steel.Fe_g / steel_g * 100, 3),
            Mn_wtpct=0.0,
            Si_wtpct=round(req.steel.Si_g / steel_g * 100 * 0.94, 4),
            Al_wtpct=round(req.target.value, 6),
            O_wtpct=round(o_ppm / 1e4, 5),
            O_ppm=o_ppm,
            S_wtpct=round(req.steel.S_g / steel_g * 100 * 0.82, 5),
            total_g=round(steel_g, 2),
        ),
        slag=SlagResult(
            CaO_wtpct=round(req.slag.CaO_g / slag_g * 100 * 1.05, 2),
            Al2O3_wtpct=round(req.slag.Al2O3_g / slag_g * 100 * 0.95, 2),
            SiO2_wtpct=round(req.slag.SiO2_g / slag_g * 100 * 0.88, 2),
            MnO_wtpct=0.52,
            FeO_wtpct=0.78,
            CaS_wtpct=2.14,
            total_g=round(slag_g + alpha * 0.6, 2),
        ),
    )


def _mock_deox_si(
    req: JobRequest, steel_g: float, slag_g: float, T_K: float
) -> CalculationResult:
    """SiC 脱氧 mock：目标元素为 Si"""
    alpha = round(req.steel.O_g * 50 + 0.003, 4)
    o_ppm = round(max(2, req.steel.O_g * 1e4 * 0.35), 1)
    return CalculationResult(
        alpha_g=alpha,
        solve_species=req.solve_species,
        T_K=T_K,
        P_atm=req.conditions.P_atm,
        steel=SteelResult(
            Fe_wtpct=round(req.steel.Fe_g / steel_g * 100, 3),
            Mn_wtpct=0.0,
            Si_wtpct=round(req.target.value, 6),
            Al_wtpct=round(req.steel.Al_g / steel_g * 100 * 0.90, 5),
            O_wtpct=round(o_ppm / 1e4, 5),
            O_ppm=o_ppm,
            S_wtpct=round(req.steel.S_g / steel_g * 100 * 0.85, 5),
            total_g=round(steel_g, 2),
        ),
        slag=SlagResult(
            CaO_wtpct=round(req.slag.CaO_g / slag_g * 100 * 1.02, 2),
            Al2O3_wtpct=round(req.slag.Al2O3_g / slag_g * 100 * 0.97, 2),
            SiO2_wtpct=round(req.slag.SiO2_g / slag_g * 100 * 1.10, 2),
            MnO_wtpct=0.45,
            FeO_wtpct=0.65,
            CaS_wtpct=1.80,
            total_g=round(slag_g + alpha * 0.5, 2),
        ),
    )


def _mock_desulfurization(
    req: JobRequest, steel_g: float, slag_g: float, T_K: float
) -> CalculationResult:
    alpha = round(req.steel.S_g * 35 + 0.005, 4)
    o_ppm = round(max(3, req.steel.O_g * 1e4 * 0.73), 1)
    return CalculationResult(
        alpha_g=alpha,
        solve_species=req.solve_species,
        T_K=T_K,
        P_atm=req.conditions.P_atm,
        steel=SteelResult(
            Fe_wtpct=round(req.steel.Fe_g / steel_g * 100, 3),
            Mn_wtpct=0.0,
            Si_wtpct=round(req.steel.Si_g / steel_g * 100 * 0.92, 4),
            Al_wtpct=round(req.steel.Al_g / steel_g * 100 * 0.86, 5),
            O_wtpct=round(o_ppm / 1e4, 5),
            O_ppm=o_ppm,
            S_wtpct=round(req.target.value, 6),
            total_g=round(steel_g, 2),
        ),
        slag=SlagResult(
            CaO_wtpct=round(req.slag.CaO_g / slag_g * 100 * 0.96, 2),
            Al2O3_wtpct=round(req.slag.Al2O3_g / slag_g * 100 * 0.93, 2),
            SiO2_wtpct=round(req.slag.SiO2_g / slag_g * 100 * 0.85, 2),
            MnO_wtpct=0.41,
            FeO_wtpct=0.58,
            CaS_wtpct=5.83,
            total_g=round(slag_g + alpha * 0.8, 2),
        ),
    )
