"""PDS navigation order without replacing buttons, handlers or labels."""
from pathlib import Path
import re

APP = (Path(__file__).resolve().parents[1] / 'static/app.js').read_text()


def test_pds_job_flow_sidebar_places_todo_before_all_jobs():
    order, = re.findall(r'if\(pdsJobCol\)\s*\[([^\]]+)\]\.forEach', APP)
    assert [name.strip() for name in order.split(',')] == [
        'navJobFlow', 'navMyAssignments', 'navAllJobs', 'navTechnicalLibrary', 'navDoorLogs']
    assert 'navMyAssignments.innerHTML = ' in APP and 'id=\"badgeMyAssignments\"' in APP
    assert 'btn.innerHTML = `<span>All Jobs</span><small>Search Job History</small>`;' in APP
