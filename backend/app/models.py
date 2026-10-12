# -*- coding: utf-8 -*-
"""Pydantic 数据模型"""
from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


# ─── 枚举 ────────────────────────────────────────────────

class CalcType(str, Enum):
    deoxidation = "deoxidation"
    desulfurization = "desulfurization"


class JobStatus(str, Enum):
    pending = "pending"
    running = "running"
    completed = "completed"
    failed = "failed"


# ─── 请求模型 ────────────────────────────────────────────

class SteelInput(BaseModel):
    Fe_g: float = Field(..., gt=0, description="Fe (g)")
    Mn_field: str = Field("", description="Mn 字段（留空=不加入Mn）")
    Si_g: float = Field(..., ge=0, description="Si (g)")
    Al_g: float = Field(..., ge=0, description="Al (g)")
    O_g: float = Field(..., ge=0, description="O (g)")
    S_g: float = Field(..., ge=0, description="S (g)")


class SlagInput(BaseModel):
    CaO_g: float = Field(..., ge=0, description="CaO (g)")
    Al2O3_g: float = Field(..., ge=0, description="Al₂O₃ (g)")
    SiO2_g: float = Field(..., ge=0, description="SiO₂ (g)")
    MnO_g: float = Field(0.0, ge=0, allow_inf_nan=False, description="MnO (g)")
    FeO_g: float = Field(0.0, ge=0, allow_inf_nan=False, description="FeO (g)")
    MgO_g: float = Field(0.0, ge=0, allow_inf_nan=False, description="MgO (g)")


class SlagParts(BaseModel):
    """脱氧初始渣质量份；与实际克数分开保存，不在模型读取时换算。"""
    model_config = ConfigDict(extra="forbid", strict=True)

    Al2O3: float = Field(..., ge=0, allow_inf_nan=False)
    SiO2: float = Field(..., ge=0, allow_inf_nan=False)
    MnO: float = Field(..., ge=0, allow_inf_nan=False)
    FeO: float = Field(..., ge=0, allow_inf_nan=False)
    CaO: float = Field(..., ge=0, allow_inf_nan=False)
    MgO: float = Field(..., ge=0, allow_inf_nan=False)


class ConditionsInput(BaseModel):
    T_C: float = Field(..., description="温度 (°C)")
    P_atm: float = Field(1.0, gt=0, description="压力 (atm)")


class TargetInput(BaseModel):
    element: str = Field(..., description="目标元素 (Al / Si / S)")
    value: float = Field(..., gt=0, description="目标含量值")
    unit: str = Field("wtpct", description="单位: ppm | wtpct")


class JobRequest(BaseModel):
    calc_type: CalcType
    steel: SteelInput
    slag: Optional[SlagInput] = Field(None, description="实际初始渣质量 (g)，质量份提交时由后端计算")
    slag_parts: Optional[SlagParts] = Field(None, description="脱氧初始渣质量份，优先用于换算为 1 g")
    conditions: ConditionsInput
    target: TargetInput
    solve_species: str = Field("Al", description="求解物质（白名单校验）")
    alpha_guess: float = Field(0.5, gt=0, description="Alpha 初始猜测值")
    alpha_max: float = Field(10.0, gt=0, description="ESTA 搜索上限 (g)")
    material_id: Optional[str] = Field(None, description="工业物料ID")
    purity: Optional[float] = Field(None, gt=0, le=100, description="纯度百分比")

    @model_validator(mode="after")
    def require_slag_input(self):
        if self.slag is None and self.slag_parts is None:
            raise ValueError("请提供渣质量 slag 或脱氧渣质量份 slag_parts")
        return self


# ─── 结果模型 ────────────────────────────────────────────

class SteelResult(BaseModel):
    Fe_wtpct: float = 0.0
    Mn_wtpct: float = 0.0
    Si_wtpct: float = 0.0
    Al_wtpct: float = 0.0
    O_wtpct: float = 0.0
    O_ppm: float = 0.0
    S_wtpct: float = 0.0
    total_g: float = 0.0


class SlagResult(BaseModel):
    CaO_wtpct: float = 0.0
    Al2O3_wtpct: float = 0.0
    SiO2_wtpct: float = 0.0
    MnO_wtpct: float = 0.0
    FeO_wtpct: float = 0.0
    MgO_wtpct: float = 0.0
    CaS_wtpct: float = 0.0
    total_g: float = 0.0


class CalculationResult(BaseModel):
    alpha_g: float = Field(..., description="求解物质需要量 (g)")
    solve_species: str = Field("Al", description="求解物质名称")
    T_K: float = 0.0
    P_atm: float = 1.0
    steel: SteelResult = Field(default_factory=SteelResult)
    slag: SlagResult = Field(default_factory=SlagResult)
    material_id: Optional[str] = Field(None, description="工业物料ID")
    material_name: Optional[str] = Field(None, description="工业物料名称")
    purity: Optional[float] = Field(None, description="纯度百分比")
    material_amount_g: Optional[float] = Field(None, description="工业物料用量 (g)")


# ─── 响应模型 ────────────────────────────────────────────

class JobResponse(BaseModel):
    job_id: str
    status: JobStatus
    calc_type: Optional[CalcType] = None
    created_at: Optional[str] = None
    request: Optional[JobRequest] = None
    result: Optional[CalculationResult] = None
    error: Optional[str] = None


class JobListItem(BaseModel):
    job_id: str
    status: JobStatus
    calc_type: CalcType
    created_at: str
    solve_species: str = "Al"
    material_id: Optional[str] = None
