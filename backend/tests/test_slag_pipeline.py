import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.models import JobRequest
from app.services.slag_conversion import prepare_calculation
from app.services.template_renderer import render_job_templates
from app.services.result_parser import parse_result_xml
from .test_slag_conversion import request_data


def test_extended_macro_uses_converted_masses_and_base_template(tmp_path, monkeypatch):
    monkeypatch.setenv("WORK_ROOT", str(tmp_path))
    req = prepare_calculation(JobRequest.model_validate(request_data()))
    paths = render_job_templates("extended", req)
    equi = paths["equi_path"].read_text("utf-8")
    mac = paths["mac_path"].read_text("utf-8")
    assert "0.4 CaO" in equi
    assert "0.2 Al2O3" in equi
    assert "0.15 SiO2" in equi
    assert "SET REACTANT ADD MnO solid" in mac
    assert "SET REACTANT MnO MASS 0.1" in mac
    assert "SET REACTANT FeO MASS 0.1" in mac
    assert "SET REACTANT MgO MASS 0.05" in mac
    assert "SET SELECT COMPOUND + FToxid" in mac
    assert "SET SELECT SOLUTION + FToxid-SLAGA" in mac
    assert "{{" not in equi + mac
    assert mac.index("OPEN ") < mac.index("SET REACTANT") < mac.index("CALC")
    assert b"\r\r\n" not in paths["mac_path"].read_bytes()


def test_zero_additions_keep_original_macro(tmp_path, monkeypatch):
    monkeypatch.setenv("WORK_ROOT", str(tmp_path))
    data = request_data()
    data["slag_parts"].update(MnO=0, FeO=0, MgO=0)
    paths = render_job_templates("original", prepare_calculation(JobRequest.model_validate(data)))
    assert "SET REACTANT ADD" not in paths["mac_path"].read_text("utf-8")
    assert "SET SELECT" not in paths["mac_path"].read_text("utf-8")


def test_mgo_parser_uses_liquid_slag_and_keeps_denominator(tmp_path):
    xml = '''<equilib><header><species_definition>
    <solution phase_id="metal" state="Fe-liq"><species id="1" name="Fe"/></solution>
    <solution phase_id="slag" state="Slag-liq#1"><species id="2" name="MgO"/><species id="3" name="CaO"/></solution>
    <solution phase_id="solid" state="Monoxide"><species id="4" name="MgO"/></solution>
    </species_definition></header><page alpha="0.03" T="1873.15" P="1">
    <result id="1" g="100"/><result id="2" g="0.1"/><result id="3" g="0.9"/><result id="4" g="0.4"/>
    </page></equilib>'''
    path = tmp_path / "result.xml"
    path.write_text(xml, encoding="utf-8")
    result = parse_result_xml(path)
    assert result.slag.MgO_wtpct == 10
    assert result.slag.CaO_wtpct == 90
    assert result.slag.total_g == 1
    path.write_text(xml.replace('name="MgO"', 'name="MnO"'), encoding="utf-8")
    assert parse_result_xml(path).slag.MgO_wtpct == 0


@pytest.mark.asyncio
async def test_mock_slag_includes_all_initial_oxides(monkeypatch):
    from app.config import settings
    from app.services.factsage_runner import _mock_calculation
    monkeypatch.setitem(settings._cfg["mock"], "delay_seconds", 0)
    result = await _mock_calculation(prepare_calculation(JobRequest.model_validate(request_data())))
    assert result.slag.MgO_wtpct > 0
    assert result.slag.MnO_wtpct > 0
    assert result.slag.FeO_wtpct > 0
    assert sum(value for key, value in result.slag.model_dump().items() if key.endswith("_wtpct")) == pytest.approx(100, abs=.05)
    assert result.steel.total_g == 100


def test_api_persists_parts_and_effective_grams_and_rejects_bad_request(tmp_path, monkeypatch):
    from app.main import app
    from app.routers import jobs
    from app.services.job_manager import JobManager
    manager = JobManager(tmp_path / "api.db")
    monkeypatch.setattr(jobs, "job_manager", manager)
    client = TestClient(app)
    try:
        invalid = request_data()
        invalid["slag_parts"] = {key: 0 for key in invalid["slag_parts"]}
        assert client.post("/api/calculate", json=invalid).status_code == 400
        assert manager.list_all() == []
        invalid["slag_parts"]["MgO"] = "NaN"
        response = client.post("/api/calculate", json=invalid)
        assert response.status_code == 422
        invalid["slag_parts"]["MgO"] = float("nan")
        assert client.post("/api/calculate", content=json.dumps(invalid), headers={"Content-Type": "application/json"}).status_code == 422
        del invalid["slag_parts"]
        assert client.post("/api/calculate", json=invalid).status_code == 422
        response = client.post("/api/calculate", json=request_data())
        assert response.status_code == 200, response.text
        job = client.get("/api/jobs/" + response.json()["job_id"]).json()
        assert job["request"]["slag_parts"]["MgO"] == 5
        assert job["request"]["slag"]["MgO_g"] == .05
        assert sum(job["request"]["slag"].values()) == pytest.approx(1)
        row = manager._db.get(job["job_id"])
        assert json.loads(row["request"])["slag_parts"]["CaO"] == 40
    finally:
        client.close()
        manager._db.close()


def test_steel_target_totals_include_associates_only_in_metal(tmp_path):
    # 100 g 钢液；component 按 id 而非 XML 出现顺序对应组成向量。
    xml = """<file><header>
    <component id="2" name="Al" mw="27"/><component id="1" name="Fe" mw="56"/>
    <component id="3" name="O" mw="16"/><component id="4" name="Si" mw="28"/>
    <component id="5" name="S" mw="32"/>
    <species_definition><solution phase_id="2" state="FTmisc-Fe-liq">
      <species id="1" name="Fe" components="1 0 0 0 0"/>
      <species id="2" name="Al" components="0 1 0 0 0"/>
      <species id="3" name="AlO" components="0 1 1 0 0"/>
      <species id="4" name="Al2O" components="0 2 1 0 0"/>
      <species id="5" name="SiO" components="0 0 1 1 0"/>
      <species id="6" name="FeS" components="1 0 0 0 1"/>
    </solution><solution phase_id="5" state="FToxid-Slag-liq">
      <species id="7" name="Al2O3" components="0 2 3 0 0"/>
    </solution></species_definition></header><page alpha="0.2" T="1873" P="1">
      <result id="1" g="99.745"/><result id="2" g="0.01"/>
      <result id="3" g="0.043"/><result id="4" g="0.070"/>
      <result id="5" g="0.044"/><result id="6" g="0.088"/>
      <result id="7" g="3"/>
    </page></file>"""
    path = tmp_path / "result.xml"
    path.write_text(xml, encoding="utf-8")
    result = parse_result_xml(path)
    assert result.steel.total_g == 100
    assert result.steel.Al_wtpct == .091
    assert result.steel.Si_wtpct == .028
    assert result.steel.S_wtpct == .032
    assert result.slag.Al2O3_wtpct == 100
    path.write_text(xml.replace("0 2 1 0 0", "0 2 1"), encoding="utf-8")
    with pytest.raises(ValueError, match="Al2O"):
        parse_result_xml(path)


def test_solver_output_must_contain_actual_added_mass(tmp_path):
    from app.services.result_parser import validate_slag_reactants
    req = prepare_calculation(JobRequest.model_validate(request_data()))
    path = tmp_path / "result.xml"
    names = ("Al2O3", "SiO2", "MnO", "FeO", "CaO", "MgO")
    # n * mw = g; the real export uses Fortran D exponents for n.
    header = "".join(f'<reactant id="{i}" name="{name}" mw="100"/>' for i, name in enumerate(names))
    page = "".join(f'<reactant id="{i}" n="{getattr(req.slag, name + "_g") / 100:.12E}"/>' for i, name in enumerate(names))
    xml = f"<file><header>{header}</header><page>{page}</page></file>".replace("E-", "D-")
    path.write_text(xml, encoding="utf-8")
    validate_slag_reactants(path, req.slag)
    path.write_text(xml.replace('name="MgO"', 'name="Unknown"'), encoding="utf-8")
    with pytest.raises(ValueError, match="MgO"):
        validate_slag_reactants(path, req.slag)
    path.write_text(xml.replace('mw="100"', 'mw="200"'), encoding="utf-8")
    with pytest.raises(ValueError, match="实际质量"):
        validate_slag_reactants(path, req.slag)


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", [None, "missing_reactant", "wrong_target", "rounded_target"])
async def test_real_runner_checks_engine_output_before_success(problem, tmp_path, monkeypatch):
    from app.services import factsage_runner
    monkeypatch.setenv("WORK_ROOT", str(tmp_path))
    req = prepare_calculation(JobRequest.model_validate(request_data()))
    paths = render_job_templates("engine-output", req)
    names = ("Al2O3", "SiO2", "MnO", "FeO", "CaO", "MgO")
    header = "".join(f'<reactant id="{i}" name="{name}" mw="100"/>' for i, name in enumerate(names))
    amounts = "".join(f'<reactant id="{i}" g="{getattr(req.slag, name + "_g")}"/>' for i, name in enumerate(names))
    xml = f'''<file><header>{header}<species_definition>
      <solution phase_id="steel" state="Fe-liq"><species id="fe" name="Fe"/><species id="al" name="Al"/></solution>
      <solution phase_id="slag" state="Slag-liq#1"><species id="mg" name="MgO"/><species id="ca" name="CaO"/></solution>
      </species_definition></header><page alpha="0.05" T="1873.15" P="1">{amounts}
      <result id="fe" g="99.97"/><result id="al" g="0.03"/>
      <result id="mg" g="0.05"/><result id="ca" g="0.95"/>
      </page></file>'''
    if problem == "missing_reactant":
        xml = xml.replace('name="MgO" mw=', 'name="Unknown" mw=')
    if problem == "wrong_target":
        xml = xml.replace('id="al" g="0.03"', 'id="al" g="0.3"')
    if problem == "rounded_target":
        # 超差 0.0001004 wt%，不能先舍入到 0.029900 再判定。
        xml = xml.replace('g="99.97"', 'g="99.9701004"').replace('g="0.03"', 'g="0.0298996"')
    (paths["out_dir"] / "result.xml").write_text(xml, encoding="utf-8")
    monkeypatch.setattr(factsage_runner, "_run_factsage_blocking", lambda path: 0)
    if problem:
        with pytest.raises(ValueError):
            await factsage_runner._real_calculation(req, paths)
    else:
        result = await factsage_runner._real_calculation(req, paths)
        assert result.steel.Al_wtpct == .03
        assert result.slag.MgO_wtpct == 5
