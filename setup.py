"""Build hook: keep the dev-only benchmark out of distributions (G1④).

`terminus.bench` is the mainline-comparison harness and references the hermes
CLI; it must not ship in the built wheel/sdist. The module stays in the
repository for tests, acceptance (2.3/2.6) and historical reports; only the
built package omits it.
"""
from setuptools import setup
from setuptools.command.build_py import build_py as _build_py

EXCLUDE = {("terminus", "bench")}  # (package, module) pairs


class build_py(_build_py):
    def find_package_modules(self, package, package_dir):
        mods = super().find_package_modules(package, package_dir)
        return [m for m in mods if (m[0], m[1]) not in EXCLUDE]


setup(cmdclass={"build_py": build_py})
