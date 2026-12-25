import os
from glob import glob

from setuptools import setup

package_name = "etos_eval"

setup(
    name=package_name,
    version="0.1.0",
    packages=[package_name],
    data_files=[
        ("share/ament_index/resource_index/packages", ["resource/" + package_name]),
        ("share/" + package_name, ["package.xml"]),
    ],
    install_requires=["setuptools"],
    zip_safe=True,
    maintainer="etos",
    maintainer_email="etos@example.com",
    description="Event-driven metrics and report for ETOS",
    license="Apache-2.0",
    tests_require=["pytest"],
    entry_points={
        "console_scripts": [
            "eval_node = etos_eval.eval_node:main",
            "etos_report = etos_eval.cli:main",
        ],
    },
)
