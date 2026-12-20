# User Guide - Mobile Test Recorder

**Version:** 2.0  
**Date:** 2026-01-12  
**Target Audience:** QA Engineers, Developers, DevOps

---

## Table of Contents

1. [Quick Start](#quick-start)
2. [Crawling an app that requires sign-in](#crawling-an-app-that-requires-sign-in)
3. [Use Cases](#use-cases)
4. [Common Workflows](#common-workflows)
5. [Advanced Scenarios](#advanced-scenarios)
6. [Troubleshooting](#troubleshooting)
7. [Best Practices](#best-practices)

---

## Quick Start

### Installation

```bash
# Install framework
pip install -e .

# Install Rust core (optional, 16x speedup)
pip install -e ".[rust]"

# Verify installation
mobiscout --version
```

### First Test

```bash
# Initialize configuration
mobiscout config init

# Run your first analysis
mobiscout business analyze app/src --output analysis.json

# View results
mobiscout business report analysis.json
```

---

## Crawling an app that requires sign-in

Most apps worth testing put their real screens behind a login, and a crawl without
credentials maps exactly one screen: the sign-in form. Give the crawl the credentials and
it passes the gate and maps what is behind it.

```bash
export MOBISCOUT_LOGIN_PASSWORD='...'          # keep it out of your shell history
mobiscout crawl --package com.example.app --login-user demo
```

`--login-submit` sets the button label to tap ("Log in" by default). The crawl fills the
first screen that has text fields, taps that button, and carries on.

The credentials are a test account's, and the kit keeps them in one file: `.env` at its root
(`MOBISCOUT_LOGIN_USER='demo'`, ...), so its tests sign in as generated. A test that has to sign
in reads `MOBISCOUT_LOGIN_USER` and `MOBISCOUT_LOGIN_PASSWORD` from the environment when they are
set there, else from `.env`, and fails naming the variable when it is in neither. The kit's
README names them under *Before you run* (without the values), with how Maestro and Espresso get
them. Nothing else in the kit holds them: a value the app shows back ("Signed in as demo") is
left out of the kit's tests and reports, and with network capture on, `network.har` and the
mocks built from it hold `<MOBISCOUT_LOGIN_PASSWORD>` (and so on) where the traffic held the
value.

### Two-factor

A one-time code is a **second** gate, passed after the password:

```bash
export MOBISCOUT_LOGIN_PASSWORD='...'
export MOBISCOUT_OTP_SECRET='JBSWY3DPEHPK3PXP'   # Base32, from the authenticator enrolment
mobiscout crawl --package com.example.app --login-user demo --otp-submit Verify
```

The code is computed on your machine from the secret — nothing is sent anywhere. The secret
goes to the kit's `.env` with the password, and a generated test computes the code the same way,
from `MOBISCOUT_OTP_SECRET` (Maestro flows cannot, and stop at the code screen).
Use a **test account**, not a real one.

The same fields are in the IDE plugin's *Generate Test Kit* dialog (Login username /
password / 2FA secret), so this works the same way from Android Studio or IntelliJ.

### What you get

Screens reached only after signing in are tagged as behind-auth, and the generated tests
for them start with the sign-in steps — so each test can run on its own, from a fresh app.

### If the crawl still stops at the login

- **The submit label doesn't match.** Pass the button's visible text with `--login-submit`.
- **The fields aren't recognised.** The crawl matches a field by its hint or label
  containing "user"/"password"; a field labelled something else needs a waypoint config
  through the daemon/plugin path.
- **The sign-in is a web page.** That works — the crawl waits for the page to load and
  fills the form — but the page must render its fields as real inputs.
- **The account has extra steps** (device confirmation, a captcha). A captcha is
  deliberately never solved; use a test account without one.

---

## Use Cases

### 1. 🔍 Legacy Codebase Analysis

**Scenario:** You inherited a mobile app with no documentation, need to understand business logic.

**Solution:**

```bash
# Analyze entire codebase
mobiscout business analyze android/src --output analysis.json

# Generate human-readable report
mobiscout business report analysis.json --format html

# View in browser
open business_logic_report.html
```

**Output:**

- Validation patterns (email, phone, password)
- Authentication flows (login, logout, token management)
- State management (Redux, MobX, Riverpod)
- API integrations
- Error handling

**Real Example:**

```bash
$ mobiscout business analyze myapp/src
✓ Analyzed 450 files in 2.5s (Rust core)
✓ Found 1,247 patterns:
  - Validation: 312
  - Authentication: 89
  - State Management: 156
  - API Integration: 423
  - Error Handling: 267
```

---

### 2. 🔧 Broken Tests Auto-Repair

**Scenario:** After UI redesign, 30% of tests fail with "Element not found".

**Solution:**

```bash
# Run tests (they will fail)
pytest tests/

# Auto-heal failures
mobiscout heal auto \
  --test-results results/junit.xml \
  --screenshots screenshots/ \
  --confidence 0.7 \
  --commit

# Re-run tests
pytest tests/
```

**What Happens:**

1. Healing engine captures screenshots
2. ML classifier identifies element types
3. 8 strategies try to find new selectors
4. Best match (confidence >0.7) is selected
5. Test files automatically updated
6. Changes committed to Git

**Success Rate:** 92%

**Real Example:**

```bash
$ mobiscout heal auto --test-results junit.xml --commit
✓ Analyzed 47 failures
✓ Healed 43 automatically (92%)
  - Fuzzy text match: 18
  - ML classification: 15
  - Sibling navigation: 10
✗ Manual review needed: 4
✓ Created commit: "fix: auto-heal 43 selectors"
```

---

### 3. 🤖 ML Model Training

**Scenario:** Your app uses custom UI components not in universal model.

**Solution:**

```bash
# Collect training data from your app
mobiscout ml collect-data \
  --app com.myapp \
  --output training_data.json

# Train custom model
mobiscout ml train \
  --data training_data.json \
  --output models/myapp_model.pkl \
  --test-size 0.2

# Evaluate model
mobiscout ml evaluate models/myapp_model.pkl

# Use custom model
mobiscout config set ml.model_path models/myapp_model.pkl
```

**Model Metrics:**

- Accuracy: 94%
- Precision: 0.93
- Recall: 0.92
- F1-Score: 0.92

---

### 4. 🚀 CI/CD Integration

**Scenario:** Integrate mobile tests into GitHub Actions pipeline.

**Solution:**

```bash
# Generate GitHub Actions workflow
mobiscout ci init --platform github-actions

# Customize generated file
# .github/workflows/mobile-tests.yml
```

**Generated Workflow:**

```yaml
name: Mobile Tests

on: [push, pull_request]

jobs:
  test:
    runs-on: ubuntu-latest
    
    steps:
      - uses: actions/checkout@v3
      
      - name: Setup
        run: pip install -e ".[rust]"
      
      - name: Run Tests
        run: mobiscout parallel run tests/ --workers 4
      
      - name: Auto-Heal Failures
        if: failure()
        run: mobiscout heal auto --commit
      
      - name: Security Scan
        run: mobiscout security scan app.apk
      
      - name: Accessibility Check
        run: mobiscout a11y scan tests/
      
      - name: Upload Reports
        uses: actions/upload-artifact@v3
        with:
          name: test-reports
          path: reports/
```

**Other Platforms:**

```bash
# GitLab CI
mobiscout ci init --platform gitlab

# Jenkins
mobiscout ci init --platform jenkins

# CircleCI
mobiscout ci init --platform circleci
```

---

### 5. ⚡ Parallel Test Execution

**Scenario:** Test suite takes 2 hours, need to reduce to 20 minutes.

**Solution:**

```bash
# Create device pool
mobiscout parallel create-pool \
  --name qa-pool \
  --devices emulator-5554,emulator-5555,device-001

# Run tests in parallel
mobiscout parallel run tests/ \
  --pool qa-pool \
  --strategy duration-based \
  --workers 6

# Monitor execution
mobiscout parallel status
```

**Sharding Strategies:**

- **round-robin**: Distribute tests evenly
- **file-based**: One file per shard
- **duration-based**: Balance by estimated duration
- **hash-based**: Consistent sharding

**Real Example:**

```bash
$ mobiscout parallel run tests/ --workers 6 --strategy duration-based
✓ Created 6 shards (duration-based)
  - Shard 1: 47 tests (~18 min)
  - Shard 2: 52 tests (~19 min)
  - Shard 3: 45 tests (~17 min)
  - Shard 4: 48 tests (~18 min)
  - Shard 5: 51 tests (~19 min)
  - Shard 6: 49 tests (~18 min)

Running in parallel...
✓ All shards completed in 19.3 minutes (was 2h 15min)
Speedup: 7x
```

---

### 6. 🔒 Security Audit

**Scenario:** Before production release, audit app for security issues.

**Solution:**

```bash
# Scan APK/IPA
mobiscout security scan app.apk \
  --output security-report.json \
  --format html

# View report
open security-report.html

# Compare with baseline
mobiscout security compare \
  --baseline v1.0-security.json \
  --current security-report.json
```

**Checks (OWASP Mobile Top 10):**

- M1: Improper Platform Usage
- M2: Insecure Data Storage
- M3: Insecure Communication
- M4: Insecure Authentication
- M5: Insufficient Cryptography
- M6: Insecure Authorization
- M7: Client Code Quality
- M8: Code Tampering
- M9: Reverse Engineering
- M10: Extraneous Functionality

**Real Example:**

```bash
$ mobiscout security scan myapp.apk
⚠ Found 12 security issues:

🔴 CRITICAL (2):
  - Hardcoded API keys in BuildConfig
  - Debug mode enabled in release build

🟠 HIGH (4):
  - No certificate pinning
  - Weak encryption (DES)
  - Backup allowed in manifest
  - Root detection missing

🟡 MEDIUM (6):
  - Exported activities without permission
  - WebView allows file access
  - ...

✓ Report saved: security-report.html
```

---

### 7. ♿ Accessibility Testing

**Scenario:** Ensure app meets WCAG 2.1 AAA standards.

**Solution:**

```bash
# Scan for accessibility issues
mobiscout a11y scan tests/ \
  --wcag-level AAA \
  --output a11y-report.html

# Get fix suggestions
mobiscout a11y fix-suggestions --screen LoginScreen

# Generate compliance report
mobiscout a11y report a11y-results.json
```

**Checks:**

- Contrast ratio (7:1 for AAA)
- Touch target size (48x48 dp minimum)
- Text size (12sp minimum)
- Content descriptions
- Keyboard navigation

**Real Example:**

```bash
$ mobiscout a11y scan tests/ --wcag-level AAA
⚠ Found 23 accessibility issues:

🔴 CRITICAL (8):
  - Login button: contrast ratio 3.2:1 (needs 7:1)
  - Password input: no content description
  - Submit button: touch target 40x40dp (needs 48x48dp)
  ...

🟠 HIGH (15):
  - Text size 10sp (needs 12sp minimum)
  - Missing keyboard navigation
  ...

Compliance: 67% (needs 100% for AAA)
✓ Report saved: a11y-report.html
```

---

### 8. 📊 Load Testing

**Scenario:** Test app performance under various load conditions.

**Solution:**

```bash
# Quick smoke test
mobiscout load run tests/test_api.py --profile smoke

# Medium load test
mobiscout load run tests/test_api.py \
  --profile medium \
  --users 20 \
  --duration 600

# Custom load profile
mobiscout load run tests/test_api.py \
  --users 50 \
  --ramp-up 60 \
  --duration 1800 \
  --think-time 2
```

**Load Profiles:**

| Profile    | Users | Duration | Use Case            |
|------------|-------|----------|---------------------|
| **smoke**  | 1     | 60s      | Quick sanity check  |
| **light**  | 5     | 5 min    | Development testing |
| **medium** | 20    | 10 min   | Pre-production      |
| **heavy**  | 50    | 15 min   | Production load     |
| **stress** | 100   | 30 min   | Capacity testing    |
| **spike**  | 50    | 5 min    | Traffic spikes      |

**Real Example:**

```bash
$ mobiscout load run tests/test_checkout.py --profile medium
✓ Starting load test: 20 users, 10 minutes

Results:
  Total Requests: 4,823
  Successful: 4,791 (99.3%)
  Failed: 32 (0.7%)
  
  Response Time:
    P50: 245ms
    P95: 892ms
    P99: 1,534ms
    Max: 3,201ms
  
  Throughput: 8.1 req/s
  
  Errors:
    - Timeout: 18
    - Connection refused: 14
  
✓ Report saved: load-test-report.html
```

---

### 9. 🎭 API Mocking

**Scenario:** Backend not ready, need to test UI flows.

**Solution:**

```bash
# Record real API responses
mobiscout mock record \
  --session checkout-flow \
  --app com.myapp

# (Interact with app, complete checkout)

# Replay mocked responses
mobiscout mock replay \
  --session checkout-flow \
  --app com.myapp

# Run tests with mocks
pytest tests/test_checkout.py  # Uses mocked API
```

**Benefits:**

- ✅ Tests run without backend
- ✅ Faster execution (no network)
- ✅ Deterministic responses
- ✅ Offline development

**Real Example:**

```bash
$ mobiscout mock record --session user-flow
✓ Recording started
✓ Captured 47 API calls

$ mobiscout mock replay --session user-flow
✓ Replaying mock session "user-flow"
✓ Cache hit rate: 98.7%
✓ Average response time: 5ms (was 245ms)
```

---

### 10. 🔎 Advanced Selectors

**Scenario:** Simple ID selectors break often, need robust selectors.

**Solution:**

```bash
# Find element with advanced selector
mobiscout selector find \
  --type Button \
  --text "Login" \
  --parent "form" \
  --sibling "email input"

# Validate selector robustness
mobiscout selector validate \
  --selector "Button.text('Login')" \
  --app com.myapp

# Optimize existing selector
mobiscout selector optimize \
  --selector "//android.widget.Button[@id='login']" \
  --app com.myapp
```

**Selector Types:**

```python
# Resource ID (fragile)
selector = Selector.by_id("login_button")

# Text (fragile - changes with i18n)
selector = Selector.by_text("Login")

# Advanced (robust)
selector = (
    Selector.by_type("Button")
    .with_text("Login")
    .below(Selector.by_id("password_input"))
    .parent(Selector.by_class("LoginForm"))
    .fuzzy_match(0.8)
)
```

**Real Example:**

```python
# Find "Submit" button that's below password input
selector = (
    Selector.by_type("Button")
    .with_text("Submit")
    .below(Selector.by_id("password"))
    .within(distance=100)
)

# Works even if:
# - Button ID changes
# - Button text changes slightly ("Submit" → "Submit Order")
# - Button position shifts within 100dp
```

---

### 11. 📈 Performance Profiling

**Scenario:** App feels slow, need to find bottlenecks.

**Solution:**

```bash
# Profile test execution
mobiscout load profile tests/test_checkout.py \
  --cpu \
  --memory \
  --top 30 \
  --report profile.html

# Analyze results
open profile.html
```

**Metrics Collected:**

- CPU usage per function
- Memory allocations
- Function call counts
- Execution time breakdown
- Hot spots

**Real Example:**

```bash
$ mobiscout load profile tests/test_checkout.py --cpu --memory

Top CPU consumers:
  1. find_element()        - 42.3% (1,234 calls)
  2. screenshot()          - 18.7% (89 calls)
  3. ml_classify()         - 15.2% (567 calls)
  4. click_element()       - 8.9% (234 calls)
  5. get_page_source()     - 6.1% (45 calls)

Top Memory consumers:
  1. screenshot_cache      - 156 MB
  2. page_source_cache     - 89 MB
  3. ml_model              - 45 MB

✓ Report saved: profile.html
```

---

### 12. 📝 Documentation Generation

**Scenario:** Need to document test suite automatically.

**Solution:**

```bash
# Generate documentation
mobiscout docs generate tests/ \
  --format html \
  --output docs/

# Include test coverage
mobiscout docs generate tests/ \
  --format markdown \
  --include-coverage \
  --output TEST_DOCS.md
```

**Generated Content:**

- Test structure
- Docstring extraction
- Function signatures
- Dependencies
- Test coverage
- Complexity metrics

**Real Example:**

```bash
$ mobiscout docs generate tests/ --format html
✓ Parsed 450 test files
✓ Extracted 1,234 docstrings
✓ Generated documentation:
  - index.html
  - tests/test_login.html
  - tests/test_checkout.html
  - ...
  - coverage.html
  - complexity.html

✓ Open docs/index.html to view
```

---

## Common Workflows

### Workflow 1: Daily Development

```bash
# Morning: Pull latest, run affected tests
git pull origin main
mobiscout business select-tests --changed-files
pytest $(mobiscout business select-tests --changed-files)

# During development: Fast feedback
pytest tests/test_feature.py --fast

# Before commit: Full validation
mobiscout doctor check
pytest tests/
mobiscout security scan app-debug.apk
mobiscout a11y scan tests/

# Commit if all pass
git commit -m "feat: new feature"
```

### Workflow 2: Pre-Release

```bash
# 1. Full test suite
mobiscout parallel run tests/ --workers 8

# 2. Security audit
mobiscout security scan app-release.apk --output security.json

# 3. Accessibility check
mobiscout a11y scan tests/ --wcag-level AAA

# 4. Load testing
mobiscout load run tests/ --profile heavy

# 5. Generate reports
mobiscout report generate results/ --format html

# 6. Review and approve
open reports/index.html
```

### Workflow 3: New Team Member Onboarding

```bash
# 1. Install framework
pip install -e ".[rust]"

# 2. Initialize config
mobiscout config init

# 3. Understand codebase
mobiscout business analyze app/src --output analysis.json
mobiscout business report analysis.json --format html

# 4. Run tests locally
mobiscout doctor check
pytest tests/ -v

# 5. Learn selectors
mobiscout selector find --interactive
```

---

## Advanced Scenarios

### Scenario 1: Multi-Platform Testing

**Goal:** Test Android + iOS with single test suite

```python
# tests/conftest.py
import pytest
from framework.device_manager import DeviceManager

@pytest.fixture(params=["android", "ios"])
def driver(request):
    platform = request.param
    dm = DeviceManager()
    
    if platform == "android":
        driver = dm.create_android_driver()
    else:
        driver = dm.create_ios_driver()
    
    yield driver
    driver.quit()

# tests/test_login.py
def test_login(driver):
    # Works on both Android and iOS!
    login_page = LoginPage(driver)
    login_page.login("user@test.com", "password")
    assert dashboard_visible()
```

**Run:**

```bash
# Run on both platforms
pytest tests/test_login.py

# Or specific platform
pytest tests/test_login.py -k android
pytest tests/test_login.py -k ios
```

---

### Scenario 2: Data-Driven Testing

**Goal:** Test with 1000+ data combinations

```bash
# Generate test data
mobiscout data generate \
  --schema user_schema.json \
  --count 1000 \
  --output users.json

# Run data-driven tests
pytest tests/test_registration.py \
  --data users.json \
  --parallel 10
```

**Schema Example:**

```json
{
  "type": "object",
  "properties": {
    "email": {"type": "email"},
    "password": {"type": "string", "minLength": 8},
    "age": {"type": "integer", "minimum": 18, "maximum": 99},
    "country": {"enum": ["US", "UK", "DE", "FR"]}
  }
}
```

---

### Scenario 3: Continuous Monitoring

**Goal:** Monitor app health in production

```bash
# Setup monitoring
mobiscout observe metrics --port 9090 &

# Export to Prometheus
# prometheus.yml
scrape_configs:
  - job_name: 'mobile-tests'
    static_configs:
      - targets: ['localhost:9090']

# View metrics in Grafana
# - test_pass_rate
# - test_duration_seconds
# - healing_success_rate
# - ml_prediction_accuracy
```

---

### Scenario 4: Custom ML Model

**Goal:** Train model for domain-specific elements

```python
# collect_training_data.py
from framework.ml.data_collector import SelfLearningCollector

collector = SelfLearningCollector()

# Collect from your app
collector.start()
# ... interact with app ...
data = collector.get_collected_data()

# Label data
labeled_data = []
for element in data:
    print(f"Element: {element}")
    element_type = input("Type (Button/Input/Text): ")
    labeled_data.append({
        "features": element,
        "label": element_type
    })

# Save
save_json(labeled_data, "training_data.json")
```

```bash
# Train custom model
mobiscout ml train \
  --data training_data.json \
  --output custom_model.pkl \
  --cv-folds 10

# Use custom model
mobiscout config set ml.model_path custom_model.pkl
```

---

## Troubleshooting

### Issue 1: Tests Fail After App Update

**Symptom:** 30+ tests fail with "Element not found"

**Solution:**

```bash
# Option A: Auto-heal all
mobiscout heal auto --test-results junit.xml --commit

# Option B: Dry-run first
mobiscout heal auto --test-results junit.xml --dry-run
# Review changes
mobiscout dashboard
# Apply if OK
mobiscout heal auto --test-results junit.xml --commit

# Option C: Manual review
mobiscout heal analyze junit.xml
mobiscout dashboard  # Review in UI
# Approve/reject each change
```

---

### Issue 2: Slow Test Execution

**Symptom:** Test suite takes 2+ hours

**Solutions:**

```bash
# 1. Run in parallel
mobiscout parallel run tests/ --workers 8

# 2. Use API mocking
mobiscout mock record --session fast-flow
mobiscout mock replay --session fast-flow

# 3. Smart test selection
mobiscout business select-tests --changed-files
pytest $(mobiscout business select-tests --changed-files)

# 4. Profile and optimize
mobiscout load profile tests/ --cpu --memory
# Optimize hot spots
```

---

### Issue 3: Flaky Tests

**Symptom:** Tests pass/fail randomly

**Solutions:**

```bash
# Identify flaky tests
mobiscout doctor check --detect-flaky

# Add retries
pytest tests/ --reruns 3 --reruns-delay 1

# Use explicit waits
# In code:
from selenium.webdriver.support.ui import WebDriverWait
wait = WebDriverWait(driver, 10)
element = wait.until(EC.element_to_be_clickable((By.ID, "button")))

# Add stability checks
mobiscout selector validate --selector "..." --stability-check
```

---

### Issue 4: ML Model Poor Accuracy

**Symptom:** Model accuracy <80%

**Solutions:**

```bash
# 1. Collect more training data
mobiscout ml collect-data --app com.myapp --samples 10000

# 2. Balance dataset
mobiscout ml inspect-data training_data.json
# If imbalanced, sample more from minority classes

# 3. Try different algorithms
mobiscout ml train --algorithm random-forest --n-estimators 200
mobiscout ml train --algorithm gradient-boosting

# 4. Feature engineering
mobiscout ml train --additional-features text_length,siblings_count
```

---

## Best Practices

### 1. Selector Strategy

❌ **Bad:**

```python
# Fragile - breaks on any ID change
driver.find_element_by_id("btn_login_submit_123")

# Breaks with i18n
driver.find_element_by_xpath("//button[text()='Login']")
```

✅ **Good:**

```python
# Robust selector with fallbacks
selector = (
    Selector.by_type("Button")
    .with_content_desc("login_button")  # Accessibility
    .or_text_fuzzy("Login", 0.8)        # Fuzzy text match
    .below(Selector.by_id("password"))  # Relationship
    .within(distance=100)               # Position
)
```

---

### 2. Test Organization

❌ **Bad:**

```
tests/
  test_everything.py  # 5000 lines, 200 tests
```

✅ **Good:**

```
tests/
  unit/
    test_login.py
    test_validation.py
  integration/
    test_checkout_flow.py
    test_profile_update.py
  e2e/
    test_complete_journey.py
  conftest.py  # Shared fixtures
```

---

### 3. Configuration Management

❌ **Bad:**

```python
# Hardcoded values
API_URL = "https://api.prod.com"
DEVICE_ID = "emulator-5554"
```

✅ **Good:**

```yaml
# config.yaml
environments:
  dev:
    api_url: "https://api.dev.com"
    device: "emulator-5554"
  prod:
    api_url: "https://api.prod.com"
    device: "real-device-001"

# Use:
mobiscout config get environments.dev.api_url
```

---

### 4. CI/CD Integration

❌ **Bad:**

```yaml
# Run all tests always
- run: pytest tests/  # 2 hours
```

✅ **Good:**

```yaml
# Smart test selection
- run: |
    # Only affected tests
    CHANGED=$(git diff --name-only HEAD~1)
    TESTS=$(mobiscout business select-tests --changed-files $CHANGED)
    pytest $TESTS
    
# Parallel execution
- run: mobiscout parallel run tests/ --workers 10

# Auto-healing
- if: failure()
  run: mobiscout heal auto --commit
```

---

### 5. Observability

❌ **Bad:**

```python
# No logging
def test_checkout():
    checkout()
    assert True
```

✅ **Good:**

```python
# Structured logging + metrics
import logging
from framework.observability import metrics

logger = logging.getLogger(__name__)

def test_checkout():
    logger.info("Starting checkout test", extra={"test_id": "T-123"})
    
    with metrics.timer("checkout_duration"):
        checkout()
    
    metrics.increment("tests_passed", tags=["suite:checkout"])
    logger.info("Checkout test passed")
```

---

## Next Steps

**Learn More:**

- [Architecture](docs/ARCHITECTURE.md) - System design
- [Technical Design](docs/TECHNICAL_DESIGN.md) - Implementation details
- [CLI API](docs/CLI_API.md) - Integrating the CLI with external tools
- [Examples](examples/) - Real-world examples

**Get Help:**

- GitHub
  Issues: [github.com/VadimToptunov/Mobiscout/issues](https://github.com/VadimToptunov/Mobiscout/issues)
- Documentation: [Full docs](https://github.com/VadimToptunov/Mobiscout/tree/master/docs)

**Contribute:**

- Fork the repo
- Create feature branch
- Submit PR

---

**Built with ❤️ and 🦀 by the Mobile Test Recorder team**
