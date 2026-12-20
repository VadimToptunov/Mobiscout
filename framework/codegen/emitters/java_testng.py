"""
Java + TestNG + Appium emitter (imperative style).

Proves the IR is genuinely language-agnostic: it consumes the exact same
TestModel as the Python target, only the template and the IR->Java locator
mapping (:mod:`_java_common`) differ.
"""

from __future__ import annotations

from typing import Dict

from framework.codegen.emitters._java_common import DOTENV_CODE, TOTP_CODE, by_array, by_expr, java_str
from framework.codegen.emitters._naming import ua_escape
from framework.codegen.emitters._naming import camel, pascal
from framework.codegen.emitters.base import Emitter
from framework.codegen.ir import TestModel
from framework.codegen.targets import Target, register
from framework.core.engine import Language


class JavaTestNGEmitter(Emitter):
    target_id = "java_testng"

    #: platform of the model being emitted; read by the platform-aware locator
    #: filters. Set per-emit so a TEXT selector renders correctly for iOS.
    _platform: str = "android"

    def _register_filters(self) -> None:
        # by_expr/by_array are platform-aware (TEXT -> androidUIAutomator on
        # Android, xpath-by-label on iOS); bind the model's platform at emit time.
        self.env.filters["by_expr"] = lambda sel: by_expr(sel, self._platform)
        self.env.filters["ua_escape"] = ua_escape
        self.env.filters["by_array"] = lambda sel: by_array(sel, self._platform)
        self.env.filters["java_str"] = java_str
        self.env.globals["totp_code"] = TOTP_CODE
        self.env.globals["dotenv_code"] = DOTENV_CODE
        self.env.filters["camel"] = camel

    def emit(self, model: TestModel) -> Dict[str, str]:
        self._platform = model.platform.value
        class_name = pascal(model.name)
        content = self.env.get_template("test_file.java.j2").render(model=model, class_name=class_name)
        # Under mobiscout/ so the path matches the file's `package mobiscout;` — a flat
        # <out>/java_testng/CrawlFlow.java is what javac won't compile (path must mirror the
        # package). With mobiscout/, <out>/java_testng is a valid source root. (Not `generated/`:
        # that's a near-universal .gitignore rule, so the user's committed tests would vanish.)
        return {f"mobiscout/{class_name}.java": content}


register(
    Target(
        id="java_testng",
        language=Language.JAVA,
        runner="testng",
        binding="appium",
        file_extension=".java",
        description="Java + TestNG + Appium, imperative style",
    ),
    JavaTestNGEmitter,
)
