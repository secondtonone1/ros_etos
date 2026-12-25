from setuptools import setup

package_name = "etos_viz"

setup(
    name=package_name,
    version="0.1.0",
    packages=[package_name],
    data_files=[
        ("share/ament_index/resource_index/packages", ["resource/" + package_name]),
        ("share/" + package_name, ["package.xml"]),
    ],
    install_requires=["setuptools"],
    # 声明 pytest 后 colcon 用 pytest 收集 test/。
    # 不声明就会退回 unittest discover —— 它把 "Ran N tests" 写到 **stderr**，
    # colcon 因此把本包标成 "had stderr output"，看起来像报错，其实全过。
    # 测试文件本身用 unittest.TestCase 写，pytest 与 unittest 都能收集。
    tests_require=["pytest"],
    zip_safe=True,
    maintainer="etos",
    maintainer_email="etos@example.com",
    description="RViz visualization for ETOS",
    license="Apache-2.0",
    entry_points={
        "console_scripts": [
            "viz_node = etos_viz.viz_node:main",
        ],
    },
)
