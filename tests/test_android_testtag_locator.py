"""A Compose testTag exposed with testTagsAsResourceId has no ":id/" part. UiAutomator2
rewrites a bare ID lookup to "<pkg>:id/<tag>", so an ID locator never finds it (ChaosBank
Android gate: 0/60 kit tests passed). The kit must locate it by XPath on @resource-id,
and the locator self-check must not count a bare Android ID as resolvable."""

from framework.codegen.ir import Selector, SelectorStrategy
from framework.crawler.locator_check import resolve
from framework.crawler.models import CrawlElement
from framework.crawler.to_codegen import _selector_for


def _el(rid: str, text: str = "") -> CrawlElement:
    return CrawlElement(
        resource_id=rid,
        text=text,
        content_desc="",
        class_name="android.view.View",
        clickable=True,
        bounds=(0, 0, 10, 10),
        package="com.example",
    )


def test_compose_testtag_is_located_by_resource_id_xpath():
    sel = _selector_for(_el("home.notificationsBell"), "android")
    assert sel.strategy is SelectorStrategy.XPATH
    assert sel.value == '//*[@resource-id="home.notificationsBell"]'


def test_view_id_keeps_the_id_strategy():
    sel = _selector_for(_el("com.example:id/login_button"), "android")
    assert sel.strategy is SelectorStrategy.ID
    assert sel.value == "com.example:id/login_button"


def test_testtag_xpath_resolves_to_exactly_its_element():
    bell, other = _el("home.notificationsBell"), _el("home.root")
    sel = _selector_for(bell, "android")
    assert resolve(sel, [other, bell], "android") == [bell]


def test_bare_android_id_does_not_resolve_in_the_self_check():
    bell = _el("home.notificationsBell")
    assert resolve(Selector(SelectorStrategy.ID, "home.notificationsBell"), [bell], "android") == []
    view = _el("com.example:id/login_button")
    assert resolve(Selector(SelectorStrategy.ID, "com.example:id/login_button"), [view], "android") == [view]


def test_maestro_locates_a_testtag_xpath_by_id():
    from framework.codegen.emitters.maestro import _selector

    assert _selector(_selector_for(_el("home.notificationsBell"), "android")) == ("id", "home.notificationsBell")
