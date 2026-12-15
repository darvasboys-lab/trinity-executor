import pytest
from scripts.dashboard_navigation import ANCHOR, overlay

def test_navigation_overlay_preserves_existing_router():
    original="prefix\n"+ANCHOR+"\nsuffix"
    result=overlay(original)
    assert result.startswith("prefix\n"+ANCHOR)
    assert result.endswith("\nsuffix")
    assert result.count("location.assign('/executor/')")==1
    assert "https://" not in result

@pytest.mark.parametrize("source",["unknown",ANCHOR+ANCHOR])
def test_unknown_navigation_rejected(source):
    with pytest.raises(ValueError):
        overlay(source)
