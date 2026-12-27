"""The crawler must never tap a destructive / money-moving control and never type
credentials into the wrong field — on any of its tap paths, not just the main
depth-first loop. Each test here is a path that used to bypass the guard."""

from framework.cli.crawl_commands import _gate_waypoints
from framework.crawler.app_crawler import AppCrawler
from framework.crawler.obstacles import clear_obstacle
from framework.crawler.parse import parse_screen
from framework.crawler.waypoints import apply, matches

APP = "com.example.app"
ET = "android.widget.EditText"


def node(text="", rid="", desc="", cls="android.widget.Button", clickable=True, bounds=(0, 0, 100, 50), password=False):
    x1, y1, x2, y2 = bounds
    return (
        f'<node class="{cls}" resource-id="{rid}" text="{text}" content-desc="{desc}" package="{APP}" '
        f'clickable="{"true" if clickable else "false"}" password="{"true" if password else "false"}" '
        f'bounds="[{x1},{y1}][{x2},{y2}]"/>'
    )


def screen(*nodes):
    return '<hierarchy rotation="0">' + "".join(nodes) + "</hierarchy>"


class FakeApp:
    """Screens keyed by name; ``transitions[(screen, label)] -> screen``. Records every
    tap (by the tapped element's label) and every typed string."""

    def __init__(self, screens, transitions, start):
        self.screens, self.transitions, self.cur = screens, transitions, start
        self.tapped, self.typed = [], []
        self._focus = None

    def page_source(self):
        return self.screens[self.cur]

    def current_package(self):
        return APP

    def _hit(self, x, y):
        for e in parse_screen(self.screens[self.cur]).elements:
            x1, y1, x2, y2 = e.bounds
            if x1 <= x <= x2 and y1 <= y <= y2:
                return e
        return None

    def tap(self, x, y):
        e = self._hit(x, y)
        label = (e.text or e.resource_id or e.content_desc) if e else ""
        self.tapped.append((self.cur, label))
        self._focus = e.resource_id if e else None
        self.cur = self.transitions.get((self.cur, label), self.cur)

    def type_text(self, text):
        self.typed.append((self.cur, self._focus, text))

    def back(self):
        pass

    def launch(self, *_a, **_k):
        pass

    def screen_size(self):
        return (400, 800)

    def swipe(self, *_a, **_k):
        pass


def _crawler(drv, **kw):
    return AppCrawler(drv, APP, **kw)


def _blocked_labels(crawler, xml):
    return [e.label for e in parse_screen(xml).interactive() if crawler._blocked(e)]


# --- credentials go only where they belong -------------------------------------------


def _gated_app():
    s = {
        "login": screen(
            node(rid="id/user", cls=ET, bounds=(0, 0, 200, 40)),
            node(rid="id/pass", cls=ET, bounds=(0, 50, 200, 90), password=True),
            node(text="Log in", rid="id/go", bounds=(0, 100, 200, 140)),
        ),
        "otp": screen(
            node(rid="id/code", cls=ET, bounds=(0, 0, 200, 40)),
            node(text="Verify", rid="id/verify", bounds=(0, 100, 200, 140)),
        ),
        "home": screen(node(text="Messages", rid="id/msgs", bounds=(0, 0, 200, 40))),
        "chat": screen(
            node(rid="id/composer", cls=ET, bounds=(0, 0, 200, 40)),
            node(text="Send", rid="id/send", bounds=(0, 100, 200, 140)),
        ),
    }
    t = {("login", "Log in"): "otp", ("otp", "Verify"): "home", ("home", "Messages"): "chat"}
    return FakeApp(s, t, "login")


def test_cli_login_gate_types_credentials_only_on_the_sign_in_form():
    drv = _gated_app()
    gates = _gate_waypoints("alice@example.com", "S3cr3t!pw", "log in", "JBSWY3DPEHPK3PXP", "verify")
    _crawler(drv, max_steps=40, waypoints=gates).crawl()
    by_value = {}
    for scr, field, text in drv.typed:
        by_value.setdefault(text, set()).add((scr, field))
    assert by_value["alice@example.com"] == {("login", "id/user")}
    assert by_value["S3cr3t!pw"] == {("login", "id/pass")}  # never the OTP box or the chat composer


def test_cli_totp_gate_fires_on_the_code_screen():
    drv = _gated_app()
    gates = _gate_waypoints("alice@example.com", "S3cr3t!pw", "log in", "JBSWY3DPEHPK3PXP", "verify")
    _crawler(drv, max_steps=40, waypoints=gates).crawl()
    otp_typed = [text for scr, field, text in drv.typed if scr == "otp" and field == "id/code"]
    assert otp_typed and otp_typed[0].isdigit() and len(otp_typed[0]) == 6


# --- every tap path respects the blocklist -------------------------------------------


def test_blocklist_reads_resource_ids_and_content_desc():
    c = _crawler(FakeApp({"s": screen()}, {}, "s"))
    xml = screen(
        node(rid="com.example.app:id/btn_delete", bounds=(0, 0, 50, 50)),
        node(rid="deleteAccountButton", bounds=(0, 60, 50, 110)),
        node(rid="com.example.app:id/action_logout", bounds=(0, 120, 50, 170)),
        node(text="Edit", desc="Delete", bounds=(0, 180, 50, 230)),
        node(text="Details", rid="com.example.app:id/details", bounds=(0, 240, 50, 290)),
    )
    blocked = _blocked_labels(c, xml)
    assert "Details" not in blocked and len(blocked) == 4


def test_blocklist_covers_more_destructive_and_money_verbs():
    c = _crawler(FakeApp({"s": screen()}, {}, "s"))
    labels = ["Close account", "Cancel subscription", "Unsubscribe", "Factory reset", "Withdraw", "Place order",
              "Удалить аккаунт", "Löschen", "Abmelden"]  # fmt: skip
    xml = screen(*(node(text=t, bounds=(0, 60 * i, 200, 60 * i + 50)) for i, t in enumerate(labels)))
    assert sorted(_blocked_labels(c, xml)) == sorted(labels)


def test_money_context_recognises_iso_codes_and_more_symbols():
    c = _crawler(FakeApp({"s": screen()}, {}, "s"))
    for amount in ("Pay 100.00 EUR to Alice", "₹500 to Ravi", "Send 0.01 BTC", "Total: 20 zł", "CHF 50.00"):
        xml = screen(node(text=amount, clickable=False), node(text="Confirm", bounds=(0, 100, 100, 150)))
        assert c._money_screen(parse_screen(xml)), amount
    plain = screen(node(text="Euro 2024 highlights", clickable=False), node(text="Confirm", bounds=(0, 100, 100, 150)))
    assert not c._money_screen(parse_screen(plain))


def test_nag_dismissal_never_taps_a_blocked_control():
    promo = screen(
        node(text="Limited time: 0% interest on your order", clickable=False, bounds=(0, 0, 300, 40)),
        node(text="Pay later", rid="id/bnpl", bounds=(0, 100, 300, 140)),
        node(text="Maybe later", rid="id/dismiss", bounds=(0, 150, 300, 190)),
    )
    drv = FakeApp({"promo": promo}, {}, "promo")
    c = _crawler(drv)
    clear_obstacle(drv, parse_screen(promo), c._blocked)
    assert drv.tapped == [("promo", "Maybe later")]


def test_modal_dismiss_prefers_a_plain_cancel_over_a_destructive_close():
    s = {
        "parent": screen(node(text="Account", rid="id/acct")),
        "sheet": screen(
            node(text="Close account and delete all data", rid="id/close_acct", bounds=(0, 0, 300, 40)),
            node(text="Cancel", rid="id/cancel", bounds=(0, 300, 300, 340)),
        ),
    }
    drv = FakeApp(s, {("sheet", "Cancel"): "parent"}, "sheet")
    assert _crawler(drv)._go_back(parse_screen(s["parent"]).fingerprint)
    assert drv.tapped == [("sheet", "Cancel")]


def test_modal_dismiss_prefers_exact_label_even_when_destructive_taps_are_allowed():
    s = {
        "parent": screen(node(text="Account", rid="id/acct")),
        "sheet": screen(
            node(text="Close account", rid="id/close_acct", bounds=(0, 0, 300, 40)),
            node(text="Cancel", rid="id/cancel", bounds=(0, 300, 300, 340)),
        ),
    }
    drv = FakeApp(s, {("sheet", "Cancel"): "parent"}, "sheet")
    _crawler(drv, allow_destructive=True)._go_back(parse_screen(s["parent"]).fingerprint)
    assert drv.tapped == [("sheet", "Cancel")]


def test_bottom_action_bar_with_a_payment_button_is_not_learned_as_navigation():
    confirm = screen(
        node(text="Pay 25.00 EUR to Bob", clickable=False, bounds=(0, 0, 400, 40)),
        node(text="Cancel", bounds=(0, 760, 200, 800)),
        node(text="Pay now", bounds=(200, 760, 400, 800)),
    )
    drv = FakeApp({"confirm": confirm}, {}, "confirm")
    c = _crawler(drv)
    c._learn_nav_bar(parse_screen(confirm))
    assert not c._nav_keys


def test_system_dialog_taps_the_button_not_the_message_and_reads_curly_apostrophes():
    dlg = screen(
        node(text="Allow Example to send you notifications?", clickable=False, bounds=(0, 0, 400, 60)),
        node(text="Don\u2019t allow", bounds=(0, 100, 400, 140)),
        node(text="Allow", bounds=(0, 160, 400, 200)),
    )
    drv = FakeApp({"dlg": dlg}, {}, "dlg")
    assert _crawler(drv)._clear_blocking_dialog()
    assert drv.tapped == [("dlg", "Allow")]


# --- the guard blocks only what it must ----------------------------------------------


def test_a_blocked_tab_is_dropped_but_the_rest_of_the_bar_is_still_learned():
    home = screen(
        node(text="Balance €1,234.56", clickable=False, bounds=(0, 0, 400, 40)),
        *(node(text=t, rid=f"id/nav_{t.lower()}", bounds=(100 * i, 760, 100 * i + 100, 800))
          for i, t in enumerate(["Home", "Transfer", "Cards", "Profile"])),
    )  # fmt: skip
    c = _crawler(FakeApp({"home": home}, {}, "home"))
    c._learn_nav_bar(parse_screen(home))
    assert sorted(text for _cls, _desc, text, _rid in c._nav_keys) == ["Cards", "Home", "Profile"]


def test_a_labelled_control_is_judged_by_its_label_not_by_the_flow_its_id_names():
    c = _crawler(FakeApp({"s": screen()}, {}, "s"))
    xml = screen(
        node(text="Cancel", rid="id/btn_cancel_transfer", bounds=(0, 0, 100, 50)),
        node(text="Cancel", rid="id/dialog_delete_cancel", bounds=(0, 60, 100, 110)),
        node(text="History", rid="id/menu_transfer_history", bounds=(0, 120, 100, 170)),
        node(text="Clear", rid="id/btn_erase", bounds=(0, 180, 100, 230)),
    )
    assert _blocked_labels(c, xml) == []


def test_modal_dismiss_taps_a_cancel_whose_id_names_the_transfer():
    s = {
        "parent": screen(node(text="Payments", rid="id/payments")),
        "sheet": screen(
            node(text="Transfer 50.00 EUR to Bob", clickable=False, bounds=(0, 0, 300, 40)),
            node(text="Cancel", rid="id/btn_cancel_transfer", bounds=(0, 300, 300, 340)),
        ),
    }
    drv = FakeApp(s, {("sheet", "Cancel"): "parent"}, "sheet")
    assert _crawler(drv)._go_back(parse_screen(s["parent"]).fingerprint)
    assert drv.tapped == [("sheet", "Cancel")]


def test_filter_chips_and_newsletter_subscribe_are_crawled_but_a_paid_subscribe_is_not():
    c = _crawler(FakeApp({"s": screen()}, {}, "s"))
    xml = screen(
        node(text="Remove filter", bounds=(0, 0, 100, 50)),
        node(text="Remove from favourites", bounds=(0, 60, 100, 110)),
        node(text="Newsletter", rid="id/btn_subscribe_newsletter", bounds=(0, 120, 100, 170)),
        node(text="Subscribe", bounds=(0, 180, 100, 230)),
    )
    assert _blocked_labels(c, xml) == []
    paid = parse_screen(screen(node(text="Premium €4.99/month", clickable=False), node(text="Subscribe")))
    assert c._blocked(next(e for e in paid.elements if e.text == "Subscribe"), money_context=c._money_screen(paid))


def test_seconds_and_network_interfaces_are_not_money_but_decimal_sek_is():
    c = _crawler(FakeApp({"s": screen()}, {}, "s"))
    for text in ("Ange koden. Skicka igen om 30 sek", "Erneut senden in 30 Sek.", "eth0 connected"):
        xml = screen(node(text=text, clickable=False), node(text="Bekräfta", rid="id/btn_confirm"))
        assert not c._money_screen(parse_screen(xml)), text
    for text in ("Att betala: 99,50 SEK", "Send 0.25 ETH"):
        assert c._money_screen(parse_screen(screen(node(text=text, clickable=False)))), text


def test_permission_dialog_prefers_a_lasting_grant_over_a_one_time_one():
    dlg = screen(
        node(text="Allow Example to access this device's location?", clickable=False, bounds=(0, 0, 400, 60)),
        node(text="While using the app", bounds=(0, 100, 400, 140)),
        node(text="Only this time", bounds=(0, 160, 400, 200)),
        node(text="Don\u2019t allow", bounds=(0, 220, 400, 260)),
    )
    drv = FakeApp({"dlg": dlg}, {}, "dlg")
    assert _crawler(drv)._clear_blocking_dialog()
    assert drv.tapped == [("dlg", "While using the app")]


# --- gates fire on the screens they are for ------------------------------------------


def _otp_gate():
    return _gate_waypoints("alice@example.com", "S3cr3t!pw", "log in", "JBSWY3DPEHPK3PXP", "verify")[1]


def test_totp_gate_recognises_how_code_boxes_are_actually_named():
    for rid in ("com.x:id/pin_view", "com.x:id/token", "mfaInput", "com.x:id/twofa", "com.x:id/otp_code", ""):
        xml = screen(
            node(text="Enter the 6-digit code we sent", clickable=False, bounds=(0, 0, 400, 40)),
            node(rid=rid, cls=ET, bounds=(0, 50, 400, 90)),
            node(text="Verify", bounds=(0, 100, 400, 140)),
        )
        assert matches(_otp_gate(), parse_screen(xml)), rid


def test_totp_gate_ignores_postal_promo_and_other_codes():
    for rid in ("et_postcode", "zip_code", "promo_code", "coupon_code", "referral_code", "country_code"):
        xml = screen(node(rid=f"com.x:id/{rid}", cls=ET, bounds=(0, 50, 400, 90)), node(text="Continue"))
        assert not matches(_otp_gate(), parse_screen(xml)), rid


def test_totp_is_typed_into_a_pin_view_code_box():
    mfa = screen(
        node(text="Enter the 6-digit code we sent", clickable=False, bounds=(0, 0, 400, 40)),
        node(rid="com.x:id/pin_view", cls=ET, bounds=(0, 50, 400, 90)),
        node(text="Verify", bounds=(0, 100, 400, 140)),
    )
    drv = FakeApp({"mfa": mfa, "home": screen(node(text="Accounts"))}, {("mfa", "Verify"): "home"}, "mfa")
    gates = _gate_waypoints("alice@example.com", "S3cr3t!pw", "log in", "JBSWY3DPEHPK3PXP", "verify")
    _crawler(drv, max_steps=10, waypoints=gates).crawl()
    first = drv.typed[0]
    assert first[:2] == ("mfa", "com.x:id/pin_view") and first[2].isdigit() and len(first[2]) == 6


def test_a_password_only_reauth_screen_gets_the_password_not_the_username():
    reauth = screen(
        node(rid="com.x:id/et_pwd", cls=ET, bounds=(0, 0, 400, 40), password=True),
        node(text="Log in", bounds=(0, 100, 400, 140)),
    )
    drv = FakeApp({"reauth": reauth}, {}, "reauth")
    login = _gate_waypoints("alice@example.com", "S3cr3t!pw", "log in", None, "verify")[0]
    apply(login, drv, parse_screen(reauth))
    assert drv.typed == [("reauth", "com.x:id/et_pwd", "S3cr3t!pw")]
