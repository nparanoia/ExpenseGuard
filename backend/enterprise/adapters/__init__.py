"""企业内网数据源 Adapter 协议与注册表。"""

from backend.enterprise.adapters.protocol import ADAPTER_DIMENSIONS, ADAPTER_NAMES, EnterpriseSources, SourceResult
from backend.enterprise.adapters.registry import AdapterRegistry, ContextBackedSources

__all__ = [
    "ADAPTER_DIMENSIONS",
    "ADAPTER_NAMES",
    "AdapterRegistry",
    "ContextBackedSources",
    "EnterpriseSources",
    "SourceResult",
]
