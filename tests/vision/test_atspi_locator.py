"""Unit and adversarial boundary tests for AT-SPI2 UI targeting."""

from src.vision.atspi_locator import (
    AtspiNodeBox,
    AtspiTargetFinder,
    extract_role_hint,
    score_atspi_candidate,
    select_best_atspi_node,
)


def test_role_hint_and_unlabeled_icon_description_match():
    btn_roles = extract_role_hint("click settings icon")
    assert btn_roles is not None
    assert {"button", "push button", "toggle button"}.issubset(btn_roles)
    assert extract_role_hint("where is search bar") == frozenset({"text", "entry", "combo box", "search"})

    nodes = [
        AtspiNodeBox(
            name="",
            description="Open Settings",
            role="push button",
            x=1800,
            y=64,
            width=32,
            height=32,
            app_name="firefox",
        ),
        AtspiNodeBox(
            name="Settings",
            description="Settings label inside sidebar",
            role="label",
            x=200,
            y=400,
            width=80,
            height=22,
            app_name="firefox",
        ),
    ]

    best = select_best_atspi_node(
        "settings",
        nodes,
        window_bounds=(0, 36, 1920, 1044),
        query_hint="click settings icon",
    )
    assert best is not None
    assert best.role == "push button"
    assert (best.cx, best.cy) == (1816, 80)


def test_filters_hidden_disabled_out_of_window_and_short_false_positives():
    nodes = [
        # Hidden button must be ignored
        AtspiNodeBox("Save", "", "push button", 100, 100, 80, 30, showing=False, enabled=True),
        # Disabled button must be ignored
        AtspiNodeBox("Save", "", "push button", 120, 100, 80, 30, showing=True, enabled=False),
        # Button outside target window bounds must be ignored
        AtspiNodeBox("Save", "", "push button", 1700, 500, 80, 30, showing=True, enabled=True),
        # Giant non-interactive background container must be ignored
        AtspiNodeBox("Save", "", "panel", 0, 0, 1900, 1000, showing=True, enabled=True),
        # Valid visible Save button inside window
        AtspiNodeBox("Save", "", "push button", 200, 120, 70, 28, showing=True, enabled=True),
        # Word 'Look' must NOT false-match short query 'ok'
        AtspiNodeBox("Look", "", "push button", 300, 120, 60, 28, showing=True, enabled=True),
    ]

    hit_save = select_best_atspi_node("save", nodes, window_bounds=(0, 36, 1000, 900))
    assert hit_save is not None
    assert (hit_save.x, hit_save.y) == (200, 120)

    hit_ok = select_best_atspi_node("ok", nodes, window_bounds=(0, 36, 1000, 900))
    assert hit_ok is None


def test_atspi_target_finder_uses_injected_collector():
    finder = AtspiTargetFinder(
        auto_enable_bus=False,
        node_collector=lambda _apps: [
            AtspiNodeBox("New Tab", "", "push button", 280, 44, 28, 28, app_name="firefox"),
        ],
    )
    hit = finder.find_target("new tab", app_names=("firefox",), window_bounds=(0, 36, 1920, 1044))
    assert hit is not None
    assert (hit.cx, hit.cy) == (294, 58)
    assert score_atspi_candidate("", hit) == 0.0
