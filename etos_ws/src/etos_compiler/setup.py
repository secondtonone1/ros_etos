import os
from glob import glob

from setuptools import setup

package_name = "etos_compiler"

setup(
    name=package_name,
    version="0.1.0",
    packages=[package_name],
    data_files=[
        ("share/ament_index/resource_index/packages", ["resource/" + package_name]),
        ("share/" + package_name, ["package.xml"]),
        (os.path.join("share", package_name, "schemas"), glob("etos_compiler/schemas/*.json")),
        (os.path.join("share", package_name, "config"), glob("etos_compiler/config/*.yaml")),
    ],
    install_requires=["setuptools"],
    zip_safe=True,
    maintainer="etos",
    maintainer_email="etos@example.com",
    description="NL -> task graph compiler with static validation",
    license="Apache-2.0",
    tests_require=["pytest"],
    entry_points={
        "console_scripts": [
            "compiler_node = etos_compiler.compiler_node:main",
        ],
    },
)
