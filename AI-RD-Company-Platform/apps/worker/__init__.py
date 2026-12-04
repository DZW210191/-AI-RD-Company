# -*- coding: utf-8 -*-
"""worker 服务包。目录归属见 13 文档第四章表 55。

worker 与 api 同镜像不同入口，共享 packages/db、packages/contracts、
packages/adapters，避免模型适配器与工具执行逻辑在两份代码里漂移。
"""
