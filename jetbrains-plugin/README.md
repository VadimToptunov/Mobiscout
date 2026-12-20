# Mobiscout — JetBrains IDE Plugin

> **Point your IDE at a running app → get an element inventory, an interaction
> graph, and runnable tests — without leaving IntelliJ / Android Studio /
> PyCharm.**

The plugin is the IDE front-end for the [Mobiscout](../README.md)
engine: you tell it *what you have* (an app, maybe its source, known logins,
where to put results), and it hands back the artifacts a tester actually needs.

Works in **every JetBrains IDE** (IntelliJ IDEA, Android Studio, PyCharm, WebStorm,
GoLand, …) via the platform SDK — one plugin, all IDEs.

---

## The idea in one picture

```
┌──────────────────────────────────────────────────────────────────────┐
│  You point at an app and say what you want…                            │
│                                                                        │
│   app (apk / bundle id) ─┐                                             │
│   source code (optional) ─┤                                            │
│   platform: Android / iOS ─┤   ▶  Mobiscout  ▶   ┌────────┐ │
│   language + framework    ─┤        (in your IDE)            │  tests │ │
│   known logins/passwords  ─┤                                 │  graph │ │
│   where to put results    ─┘                                 │ report │ │
│                                                              └────────┘ │
└──────────────────────────────────────────────────────────────────────┘
```

---

## Inside the IDE — the tool window

```
 Mobiscout   ▶ Generate Test Kit…  |  Start Engine · Stop Engine      ● Running
┌──────────┬──────────┬───────────┬────────┬───────┐
│ Devices  │  Screen  │ Inspector │  Logs  │  PRO  │
├──────────┴──────────┴───────────┴────────┴───────┴───────────────────┐
│  ● Pixel_7_API_34  (emulator-5554)   android                          │
│  ● iPhone 15       (booted)          ios                              │
│                                                                        │
│   Boot Device… · Shut Down · Install Build…                            │
└────────────────────────────────────────────────────────────────────────┘
```

*(Screenshots for the Marketplace listing go here.)*

- **Devices** — Android emulators (adb) and iOS simulators (simctl): boot, shut down, install a build.
- **Screen** — start a session and get a live screenshot you can **click to tap**
  (Tools ▸ Mobiscout ▸ **Save Device Screenshot…** saves it to a PNG).
- **Inspector** — the UI hierarchy for the current screen; copy an element's locator or generate a
  ranked selector for it.
- **Logs** — the app's device logs (logcat / simctl), streamed.
- **PRO** — your licence tier.

---

## The Generate dialog collects exactly what you have

No config files, no setup step. The dialog opens filled in from the open project (package or
bundle id, platform, a running device); "Detect in another folder…" covers apps outside it:

| You provide | Used for |
|---|---|
| **App** — package / bundle id (optionally a build to install first) | what to crawl |
| **Platform** — Android / iOS, and the device | where to crawl |
| **Language + framework** — pytest, TestNG, WebdriverIO, … | which tests to emit |
| **Login** *(optional)* — username, password, 2FA (TOTP) secret | so the crawl gets past the sign-in |
| **Output directory** | where the kit lands in your project |

*(The platform and language you pick are remembered in the plugin's settings — see `MTRSettings`.
The password and the 2FA secret are never stored: the generated kit reads them from environment
variables.)*

---

## …and hands back a full test kit

The engine crawls the running app and produces (see a real, generated example in
[`examples/shop_demo/`](../examples/shop_demo)):

**A typed element inventory** — every element with a semantic type and a ready locator:

| Element | Type | Locator |
|---|---|---|
| Email | input | `accessibility_id=Email` |
| Password | input | `accessibility_id=Password` |
| Remember me | checkbox | `id=…:id/remember` |
| Sign in | button | `id=…:id/signin` |

**An interaction graph** of the app (renders on GitHub / in the IDE Markdown preview):

```mermaid
flowchart TD
    N1(["Login"]) -->|"tap Sign in"| N2["Catalog"]
    N2 -->|"tap product"| N3["Product"]
    N2 -->|"tap Cart"| N4["Cart"]
    N3 -->|"Add to cart"| N4
```

**Runnable tests** — including multi-step paths that *fill forms*, not just navigate,
generated in your chosen language (Python, Java, Kotlin, JavaScript, C# or Maestro flows;
Page-Object or BDD). Plus defect tests for crashes and error screens the crawl ran into, and,
if you tick the box in the dialog, fuzz tests with adversarial inputs per form.

---

## Features

- ✅ **Generate Test Kit…** (Tools ▸ Mobiscout, and the tool window): autonomous crawl → element
  inventory + interaction graph + runnable tests, cancellable with a partial kit kept
- ✅ Codegen for Python · Java · Kotlin · JavaScript · C# · Maestro (Page-Object + BDD), one suite
  for Android + iOS when the project holds both apps
- ✅ Crawl over adb (Android) or Appium (Android UiAutomator2 + iOS XCUITest)
- ✅ Device management (Android emulators via adb, iOS simulators via simctl), **Install Build…**
- ✅ Live screenshot with **click-to-tap**, **Save Device Screenshot…**
- ✅ UI inspector with **Copy Locator** and **Generate Selector** (ranked), streamed device logs
- ✅ Project autodetect + remembered settings (platform, language, devices, engine auto-start)
- ✅ **Start / Stop Mobiscout Engine**, **Refresh Devices**; JSON-RPC bridge to the engine (`mobiscout daemon`)

---

## Requirements

- A JetBrains IDE **2024.3+** (IntelliJ, Android Studio, PyCharm, …)
- The engine: nothing to install. On first use the plugin downloads the self-contained engine for
  your OS from the [GitHub releases](https://github.com/VadimToptunov/Mobiscout/releases) and checks
  its SHA-256. If that isn't possible, a `mobiscout` CLI on your PATH is used instead.
- Android: the Android SDK (`adb`) and an emulator or a connected device. Crawling over adb needs
  nothing else.
- iOS: macOS with Xcode (`simctl`) and a simulator, plus Node and Appium with the `xcuitest` driver,
  which you install yourself (`npm i -g appium`, `appium driver install xcuitest`). Once installed,
  Mobiscout starts the Appium server for the crawl.
- Running a generated Appium-based suite needs Appium with its driver and the suite's own
  toolchain (Python, JDK, Node or .NET).

## Install

**From source**
```bash
cd jetbrains-plugin
./gradlew buildPlugin
# then IDE ▸ Settings ▸ Plugins ▸ ⚙ ▸ Install Plugin from Disk…
#   build/distributions/mobiscout-*.zip
./gradlew runIde   # or launch a sandbox IDE with the plugin
```
*Marketplace listing: coming soon.*

## Architecture

```
JetBrains IDE plugin (Kotlin)                 CLI engine (Python + rust_core)
  ToolWindow: Devices · Screen                  mobiscout daemon  (JSON-RPC 2.0)
             · Inspector · Logs      ⇄  stdio  ├─ device mgmt · screenshots
  Settings · Actions                            ├─ autonomous crawl → kit
  JsonRpcClient                                 ├─ codegen (Python · Java · Kotlin · JS · C# · Maestro)
                                                └─ project detect · ranked selectors · logs
```

## License

MIT — see [LICENSE](../LICENSE).
