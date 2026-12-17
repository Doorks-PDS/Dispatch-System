"""PRIO Coin remains a protected, explicitly labeled prototype."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def test_prio_preview_admin_navigation_is_explicit():
    frontend = (ROOT / 'static' / 'app.js').read_text(encoding='utf-8')
    backend = (ROOT / 'main.py').read_text(encoding='utf-8')
    assert "<span>PRIO Coin</span><small>Admin Fund Preview</small>" in frontend
    assert "navPrioCoinPreview.hidden = true" in frontend
    handler = frontend.split("navPrioCoinPreview.addEventListener('click'", 1)[1].split("});", 1)[0]
    assert handler.index("if (activePlatform !== 'pds' || currentUser?.role !== 'office_admin') return;") < handler.index("renderPrioCoinWorkspace();")
    assert "window.open('/pds/prio-coin-preview'" not in frontend
    assert 'setVisible(navPrioCoinPreview, role === "office_admin" && activePlatform === "pds")' in frontend
    assert "@app.get('/pds/prio-coin-preview'" in backend
    route = backend.split("def pds_prio_preview(", 1)[1].split("\n\n", 1)[0]
    assert "getattr(request.state, 'auth_role', None) != 'office_admin'" in route
    assert ".get('active_platform', 'pds') not in ('pds', None)" in route
    assert "prio_coin_admin_preview.html" in route
    assert "pds_prio_trials_router" in backend
    assert "Simulated total" in frontend
