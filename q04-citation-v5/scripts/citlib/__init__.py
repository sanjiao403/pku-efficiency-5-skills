"""citlib · 引文追踪与关联文献发现的核心库（纯标准库）。

模块划分：
  text.py     字符串/DOI/标题/作者归一化，分词与相似度
  identity.py 论文身份记录与去重/版本合并（只标记不删除）
  ingest.py   自适应读取 case.json 与 /input 材料，抽取论文、引用边、种子
  analyze.py  方向感知的多层扩展、剪枝、停止判据、路径解释、关联发现
  emit.py     输出 result.json / CSV / Markdown 报告与自检
  online.py   可选联网（Crossref/OpenAlex/EuropePMC/Semantic Scholar），失败降级

设计铁律：只处理给定材料或真实 API 返回，绝不编造文献或引用边。
"""

__version__ = "1.0.0"
