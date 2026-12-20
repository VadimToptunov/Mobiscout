"""
Java + Cucumber-JVM + Appium emitter (BDD style).

Fills the Java x BDD cell of the target matrix. Shares the Gherkin feature with
every other BDD target (via _bdd_common) and the IR->Java locator mapping with
the imperative Java target (via _java_common) — so the feature is identical
across languages and the locators are identical across Java styles.
"""

from __future__ import annotations

from typing import Dict

from framework.codegen.emitters._bdd_common import collect_targets, render_feature
from framework.codegen.emitters._java_common import DOTENV_CODE, TOTP_CODE, by_list, java_str
from framework.codegen.emitters._naming import pascal
from framework.codegen.emitters.base import Emitter
from framework.codegen.ir import TestModel
from framework.codegen.targets import Target, register
from framework.core.engine import Language


class JavaCucumberEmitter(Emitter):
    target_id = "java_cucumber"

    def _register_filters(self) -> None:
        self.env.filters["java_str"] = java_str
        self.env.globals["totp_code"] = TOTP_CODE
        self.env.globals["dotenv_code"] = DOTENV_CODE

    def emit(self, model: TestModel) -> Dict[str, str]:
        base = pascal(model.name)
        platform = model.platform.value
        # (registry key, Java By[] literal of primary + fallbacks)
        locators = [(key, by_list(sel, platform)) for key, sel in collect_targets(model)]
        steps = self.env.get_template("steps.java.j2").render(model=model, class_name=f"{base}Steps", locators=locators)
        return {
            # The .feature is Gherkin (no package) — stays at the target root. The step defs
            # carry `package mobiscout;`, so they go under mobiscout/ to be compile-ready in
            # place (the flat kit's <out>/java_cucumber as the source root).
            f"{base}.feature": render_feature(model),
            f"mobiscout/{base}Steps.java": steps,
        }


register(
    Target(
        id="java_cucumber",
        language=Language.JAVA,
        runner="cucumber",
        binding="appium",
        file_extension=".java",
        description="Java + Cucumber-JVM + Appium, BDD/Gherkin style",
    ),
    JavaCucumberEmitter,
)
