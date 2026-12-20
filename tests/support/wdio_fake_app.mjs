// A device-free WebdriverIO world for executing generated WebdriverIO kits: installs the
// globals the page objects use ($, driver, expect) backed by a fake app model (screens of
// selector strings + transitions). Shared by the Mocha and Cucumber fake runners.
//
// Model JSON ($MOBISCOUT_FAKE_APP): {"start": int, "screens": [[selector, ...], ...],
//                                     "transitions": [[from, selector, to], ...],
//                                     "crashes": [[screen, selector], ...],  // tapping it kills the app
//                                     "backWorks": bool,  // false: Back does nothing (iOS)
//                                     "sessionKillers": [[screen, selector], ...],  // kills the SESSION:
//                                     every command fails until reloadSession()
//                                     "launch": {"script": "mobile: ...", "params": {...}},
//                                     "gate": screen}  // an app that needs launch arguments: a
//                                     relaunch of the stopped app opens on `gate` unless it is
//                                     `script` with `params` (activateApp never is). Each relaunch
//                                     is logged to $MOBISCOUT_FAKE_APP.launch.log as {"how", "ok"}

import { appendFileSync, readFileSync } from 'node:fs';

export function installFakeApp() {
    const model = JSON.parse(readFileSync(process.env.MOBISCOUT_FAKE_APP, 'utf8'));
    const app = {
        screens: model.screens.map((s) => new Set(s)),
        transitions: new Map(model.transitions.map(([from, sel, to]) => [`${from}\u0000${sel}`, to])),
        start: model.start ?? 0,
        current: model.start ?? 0,
        typed: new Map(),
        history: [],
        running: true,
        dead: false,
        killers: new Set((model.sessionKillers ?? []).map(([from, sel]) => `${from}\u0000${sel}`)),
        check() {
            if (this.dead) throw new Error('invalid session id: the session is gone');
        },
        crashes: new Set((model.crashes ?? []).map(([from, sel]) => `${from}\u0000${sel}`)),
        present(sel) {
            if (!this.running) return false;
            return this.screens[this.current].has(sel);
        },
        validInput() {
            // A validating form: a submit only advances when what was typed is plausible.
            for (const [sel, text] of this.typed) {
                const s = sel.toLowerCase();
                if ((s.includes('email') || s.includes('mail')) && !text.includes('@')) return false;
                if (s.includes('password') && text.length < 4) return false;
            }
            return true;
        },
        tap(sel) {
            if (this.killers.has(`${this.current}\u0000${sel}`)) {
                this.dead = true;
                return;
            }
            if (this.crashes.has(`${this.current}\u0000${sel}`)) {
                this.running = false;
                return;
            }
            const next = this.transitions.get(`${this.current}\u0000${sel}`);
            if (next !== undefined && this.validInput()) {
                this.history.push(this.current);
                this.current = next;
                this.typed.clear();
            }
        },
        back() {
            if (model.backWorks === false) return; // a platform without a system Back
            if (this.history.length) this.current = this.history.pop();
            this.typed.clear();
        },
        reset() {
            this.running = true;
            this.history = [];
            this.current = this.start;
            this.typed.clear();
        },
        // Start the stopped app the way `how` does; a running app just comes to the front.
        relaunch(how, params) {
            if (this.running) return;
            const wanted = how === model.launch.script ? model.launch.params : null;
            const ok =
                wanted !== null &&
                Object.entries(wanted).every(([k, v]) => JSON.stringify(params?.[k]) === JSON.stringify(v));
            appendFileSync(`${process.env.MOBISCOUT_FAKE_APP}.launch.log`, `${JSON.stringify({ how, ok })}\n`);
            this.reset();
            if (!ok) this.current = model.gate;
        },
    };

    class FakeElement {
        constructor(selector) {
            this.selector = selector;
        }
        async isExisting() {
            return app.present(this.selector);
        }
        async isDisplayed() {
            return app.present(this.selector);
        }
        async isEnabled() {
            return true;
        }
        async getText() {
            return '';
        }
        async click() {
            if (!app.present(this.selector)) throw new Error(`click on missing element ${this.selector}`);
            app.tap(this.selector);
        }
        async clearValue() {}
        async setValue(value) {
            app.typed.set(this.selector, String(value));
        }
    }

    globalThis.$ = async (selector) => {
        app.check();
        return new FakeElement(selector);
    };
    globalThis.driver = {
        async waitUntil(condition) {
            for (let i = 0; i < 5; i += 1) {
                if (await condition()) return true;
            }
            throw new Error('waitUntil condition not met');
        },
        async execute(script, params) {
            if (!model.launch) return;
            if (script === 'mobile: terminateApp' || script === 'mobile: clearApp') app.running = false;
            if (['mobile: launchApp', 'mobile: startActivity', 'mobile: activateApp'].includes(script)) {
                app.check();
                app.relaunch(script, params);
            }
        },
        async getWindowSize() {
            return { width: 1080, height: 1920 };
        },
        async isKeyboardShown() {
            return false;
        },
        async hideKeyboard() {},
        async terminateApp() {
            app.running = false;
        },
        async activateApp() {
            app.check();
            if (model.launch) app.relaunch('activateApp', {});
            else app.reset();
        },
        async reloadSession() {
            app.dead = false;
            app.reset();
        },
        async back() {
            app.back();
        },
        async queryAppState() {
            app.check();
            return app.running ? 4 : 1; // running in the foreground / not running
        },
    };
    globalThis.expect = (actual) => ({
        toBe(expected) {
            if (actual !== expected) throw new Error(`expected ${JSON.stringify(actual)} to be ${JSON.stringify(expected)}`);
        },
    });
    return app;
}
