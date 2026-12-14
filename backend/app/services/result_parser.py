# -*- coding: utf-8 -*-
"""解析 FactSage Equilib XML 结果（适配 FactSage 8.3 / 8.4）"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from pathlib import Path

from ..models import CalculationResult, SlagInput, SlagResult, SteelResult, TargetInput


class NoSolutionError(Exception):
    """FactSage 未找到解（ESTA 区间内无解）时抛出"""


def validate_slag_reactants(xml_path: Path, slag: SlagInput) -> None:
    """核对扩展宏真正加载的初始质量，不能用平衡产物质量代替。"""
    root = ET.parse(xml_path).getroot()
    header, page = root.find("header"), root.find("page")
    if header is None or page is None:
        raise ValueError("无法核对初始渣：XML 缺少 header/page")
    amounts = {node.get("id"): node for node in page.findall("reactant")}
    masses: dict[str, float] = {}
    for node in header.findall("reactant"):
        name = node.get("name", "")
        if name + "_g" not in SlagInput.model_fields:
            continue
        amount = amounts.get(node.get("id"))
        if amount is None:
            raise ValueError(f"FactSage 输出缺少 {name} 初始质量，请检查扩展宏")
        try:
            if "g" in amount.attrib:
                mass = float(amount.attrib["g"].replace("D", "E").replace("d", "e"))
            else:
                mass = float(amount.attrib["n"].replace("D", "E").replace("d", "e")) * float(node.attrib["mw"])
        except (KeyError, ValueError) as exc:
            raise ValueError(f"FactSage 输出的 {name} 初始质量无法解析") from exc
        if not math.isfinite(mass) or mass < 0:
            raise ValueError(f"FactSage 输出的 {name} 初始质量异常")
        masses[name] = masses.get(name, 0) + mass
    for field, expected in slag.model_dump().items():
        oxide = field.removesuffix("_g")
        if expected > 0 and oxide not in masses:
            raise ValueError(f"FactSage 未加载初始渣反应物 {oxide}，请检查扩展宏及数据库")
        actual = masses.get(oxide, 0)
        if not math.isclose(actual, expected, rel_tol=5e-6, abs_tol=1e-12):
            raise ValueError(f"FactSage 中 {oxide} 实际质量 {actual:.12g} g 与提交值 {expected:.12g} g 不符")


def _check_no_solution(xml_path: Path) -> bool:
    """检查同目录下的 .out 文本文件，搜索 'no solution' 或 'Target calculation aborted'"""
    out_dir = xml_path.parent
    for out_file in out_dir.glob("*.out"):
        try:
            content = out_file.read_text(encoding="utf-8", errors="ignore").lower()
            if "no solution found" in content or "target calculation aborted" in content:
                return True
        except OSError:
            continue
    return False


def _steel_target_masses(header: ET.Element, steel: ET.Element, grams: dict[str, float]) -> dict[str, float]:
    """按 Fe-liq 物种的化学计量分摊质量，返回各目标元素的总克数。"""
    totals = dict.fromkeys(("Al", "Si", "S"), 0.0)
    components = sorted(header.findall("component"), key=lambda c: int(c.attrib["id"]))
    for i, component in enumerate(components, 1):
        mw = float(component.attrib["mw"])
        if int(component.attrib["id"]) != i or not math.isfinite(mw) or mw <= 0:
            raise ValueError(f"钢液元素表第 {i} 项编号或原子量异常")
    for species in steel.iter("species"):
        g = grams.get(species.get("id"), 0.0)
        if not g:
            continue
        name = species.get("name", "")
        if not components and "components" not in species.attrib:
            # 兼容仅含单元素物种的旧 XML，不能将未知化合物当成单元素。
            if name not in ("Fe", "Mn", "Ca", "Mg", "C", "O", *totals):
                raise ValueError(f"钢液物种 {name} 缺少元素组成")
            if name in totals:
                totals[name] += g
            continue
        counts = species.get("components", "").split()
        if len(counts) != len(components):
            raise ValueError(f"钢液物种 {name} 的组成与元素表不匹配")
        weights = [float(n) * float(c.attrib["mw"]) for n, c in zip(counts, components)]
        mass = math.fsum(weights)
        if not math.isfinite(mass) or mass <= 0 or any(w < 0 for w in weights):
            raise ValueError(f"钢液物种 {name} 的组成质量异常")
        for component, weight in zip(components, weights):
            element = component.attrib["name"]
            if element in totals:
                totals[element] += g * weight / mass
    return totals


def parse_result_xml(
    xml_path: Path, solve_species: str = "Ca", *, target: TargetInput | None = None
) -> CalculationResult:
    """解析 Equilib XML 并返回结构化结果"""
    tree = ET.parse(xml_path)
    root = tree.getroot()

    header = root.find("header")
    page = root.find("page")
    if header is None or page is None:
        raise ValueError("XML 结构异常：缺少 <header> 或 <page>")

    alpha = float(page.attrib.get("alpha", "nan") or "nan")
    T = float(page.attrib.get("T", "nan") or "nan")
    P = float(page.attrib.get("P", "nan") or "nan")

    # 检测 "no solution" — alpha=0 且 T/P 正常，或 .out 文件中有关键词
    if (alpha == 0.0 and T > 0 and P > 0) or _check_no_solution(xml_path):
        raise NoSolutionError(
            "FactSage 在 ESTA 搜索区间内未找到解（no solution found within interval）"
        )

    # 检测 FactSage 是否产出了有效计算结果
    if T == 0.0 and P == 0.0 and alpha == 0.0:
        raise ValueError(
            "FactSage 计算未产出有效结果（alpha/T/P 全为 0），"
            "请检查 .equi 输入文件格式是否正确"
        )

    spec_def = header.find("species_definition")
    if spec_def is None:
        raise ValueError("XML 缺少 <species_definition>")

    # 物种 → 相映射
    species_to_phase: dict[str, str] = {}
    phaseid_to_state: dict[str, str] = {}
    for sol in spec_def.findall("solution"):
        pid = sol.attrib.get("phase_id")
        st = sol.attrib.get("state", "")
        if pid:
            phaseid_to_state[pid] = st
        for sp in sol.iter("species"):
            sid = sp.attrib.get("id")
            if sid and pid:
                species_to_phase[sid] = pid

    # 物种名称映射
    species_name: dict[str, str] = {}
    for sp in header.iter("species"):
        sid = sp.attrib.get("id")
        if sid and sid not in species_name:
            species_name[sid] = sp.attrib.get("name", sid)

    # 识别钢液和渣液相
    steel_pid = _find_phase(phaseid_to_state, "Fe-liq")
    slag_pid = _find_phase(phaseid_to_state, "Slag-liq#1") or _find_phase(
        phaseid_to_state, "Slag-liq"
    )
    if steel_pid is None:
        raise ValueError("找不到钢液相 (Fe-liq)")

    # 检查是否有有效的 result 数据
    results = page.findall("result")
    valid_results = [r for r in results if r.attrib.get("id", "")]
    if not valid_results:
        raise ValueError(
            "FactSage 结果 XML 中无有效物种数据（所有 result id 为空），"
            "计算可能未收敛或输入参数异常"
        )

    # 收集各相质量
    phase_total_g: dict[str, float] = {}
    phase_species_g: dict[str, dict[str, float]] = {}
    steel_grams: dict[str, float] = {}
    for r in valid_results:
        sid = r.attrib["id"]
        pid = species_to_phase.get(sid)
        if not pid:
            continue
        g = float(r.attrib.get("g", "0") or 0)
        if pid == steel_pid:
            if not r.get("g") or not math.isfinite(g) or g < 0:
                raise ValueError(f"钢液物种 {sid} 质量异常")
            steel_grams[sid] = steel_grams.get(sid, 0.0) + g
        phase_total_g[pid] = phase_total_g.get(pid, 0.0) + g
        sname = species_name.get(sid, sid)
        bucket = phase_species_g.setdefault(pid, {})
        bucket[sname] = bucket.get(sname, 0.0) + g

    def _wt(phase_id: str | None, species: str) -> float:
        if not phase_id:
            return 0.0
        tot = phase_total_g.get(phase_id, 0.0)
        if tot <= 0:
            return 0.0
        return 100.0 * phase_species_g.get(phase_id, {}).get(species, 0.0) / tot

    steel_phase = spec_def.find(f"solution[@phase_id='{steel_pid}']")
    steel_total = phase_total_g.get(steel_pid, 0.0)
    if steel_phase is None or not math.isfinite(steel_total) or steel_total <= 0:
        raise ValueError("钢液相 (Fe-liq) 质量无效")
    masses = _steel_target_masses(header, steel_phase, steel_grams)
    wt = {element: 100 * g / steel_total for element, g in masses.items()}
    if target is not None:
        actual = wt[target.element]
        expected = target.value / 1e4 if target.unit.lower().strip() == "ppm" else target.value
        if not math.isclose(actual, expected, rel_tol=1e-3, abs_tol=1e-4):
            raise ValueError(f"扩展渣计算未达到钢液 {target.element} 目标：实际 {actual:.10g} wt%，目标 {expected} wt%")

    o_wt = _wt(steel_pid, "O")
    steel = SteelResult(
        Fe_wtpct=round(_wt(steel_pid, "Fe"), 4),
        Mn_wtpct=round(_wt(steel_pid, "Mn"), 4),
        Si_wtpct=round(wt["Si"], 4),
        Al_wtpct=round(wt["Al"], 6),
        O_wtpct=round(o_wt, 5),
        O_ppm=round(o_wt * 1e4, 1),
        S_wtpct=round(wt["S"], 5),
        total_g=round(steel_total, 2),
    )

    slag = SlagResult(
        CaO_wtpct=round(_wt(slag_pid, "CaO"), 2),
        Al2O3_wtpct=round(_wt(slag_pid, "Al2O3"), 2),
        SiO2_wtpct=round(_wt(slag_pid, "SiO2"), 2),
        MnO_wtpct=round(_wt(slag_pid, "MnO"), 2),
        FeO_wtpct=round(_wt(slag_pid, "FeO"), 2),
        MgO_wtpct=round(_wt(slag_pid, "MgO"), 2),
        CaS_wtpct=round(_wt(slag_pid, "CaS"), 2),
        total_g=round(phase_total_g.get(slag_pid, 0.0), 2) if slag_pid else 0.0,
    )

    return CalculationResult(
        alpha_g=round(alpha, 4), solve_species=solve_species,
        T_K=T, P_atm=P, steel=steel, slag=slag
    )


def _find_phase(mapping: dict[str, str], keyword: str) -> str | None:
    for pid, state in mapping.items():
        if keyword in state:
            return pid
    return None
