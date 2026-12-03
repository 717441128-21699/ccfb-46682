"""放蜂场地预约与蜂业调度服务。

模块划分：
- config   路径与全省统一业务规则参数
- database SQLite 连接与建表
- geo      距离/坐标计算
- schemas  Pydantic 请求模型
- rules    间距、箱数上限、花期影响、打药命中等纯业务规则
- services 数据访问与业务编排（FastAPI 路由与演练脚本共用）
- seed     多省份、数百户蜂农的一季合成数据
- report   终端/CSV 报告渲染
- main     FastAPI 应用与 HTTP 路由
"""

__version__ = "1.0.0"
