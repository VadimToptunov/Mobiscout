"""
Emitter base — turns a language-agnostic :class:`TestModel` into source files.

Emitters are deliberately thin: all real syntax lives in Jinja2 templates under
``framework/codegen/templates/<target_id>/``. An emitter's job is to map the
abstract IR (selector strategies, action types) onto its language's binding and
feed the template. New language == new template folder + a thin subclass.
"""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from typing import Dict

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from framework.codegen.emitters._escape import single_line
from framework.codegen.ir import TestModel, env_inputs, uses_otp
from framework.codegen.launch_args import intent_extras

# normpath collapses the ``emitters/../templates`` hop to ``codegen/templates`` — a
# real directory. Without it, a frozen/onefile build (PyInstaller) can't resolve the
# ``..`` because ``emitters/`` isn't an on-disk dir there, and template lookup fails.
_TEMPLATE_ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "templates"))


class Emitter(ABC):
    """Base class for all language emitters."""

    #: target id, must match the template folder name under templates/
    target_id: str = ""

    def __init__(self) -> None:
        self.env = Environment(
            loader=FileSystemLoader(os.path.join(_TEMPLATE_ROOT, self.target_id)),
            trim_blocks=True,
            lstrip_blocks=True,
            keep_trailing_newline=True,
            undefined=StrictUndefined,  # fail loudly on a template typo, not silently
        )
        # Every target renders step descriptions (which carry raw element labels,
        # newlines and all) into a line comment, so the flattener is registered
        # here rather than per emitter — one target forgetting it emits a file
        # that no longer parses.
        self.env.filters["single_line"] = single_line
        # Android launch arguments as `mobile: startActivity` extras: every Appium target relaunches with them.
        self.env.filters["intent_extras"] = intent_extras
        # The variables a kit reads its sign-in values from: a template renders the lookup
        # helper only when the model types one, so a kit without a login carries none.
        self.env.globals["credentials"] = env_inputs
        # ...and whether one of them is an authenticator secret, whose code generator it renders.
        self.env.globals["otp"] = uses_otp
        self._register_filters()

    def _register_filters(self) -> None:
        """Subclasses override to add language-specific Jinja filters."""

    @abstractmethod
    def emit(self, model: TestModel) -> Dict[str, str]:
        """Return a mapping of ``{relative_path: file_contents}``.

        A single suite may produce more than one file (e.g. page objects +
        test file); returning a dict keeps that open without changing callers.
        """
        raise NotImplementedError
