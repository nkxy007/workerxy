"""Exclude legacy in-package test modules from installed runtime artifacts."""
from setuptools import setup
from setuptools.command.build_py import build_py


class RuntimeBuildPy(build_py):
    def find_package_modules(self, package, package_dir):
        return [entry for entry in super().find_package_modules(package, package_dir)
                if not entry[1].startswith('test_') and not entry[1].endswith('_test')]


setup(cmdclass={'build_py': RuntimeBuildPy})
