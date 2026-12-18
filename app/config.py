# app/config.py
from pathlib import Path

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """全局配置：通过同名环境变量覆盖默认值。"""

    printer_uri: str = "ipp://192.168.10.86:631"
    printer_name: str = "KONICA MINOLTA bizhub C368"
    lpr_host: str = "192.168.10.86"
    lpr_port: int = 515
    lpr_queue: str = "lp"
    data_dir: Path = Path("/data")
    host: str = "0.0.0.0"
    port: int = 8088
    convert_timeout: int = 120
    max_upload_mb: int = 100
    print_format: str = "pdf"

    # —— 打印机身份锁定与自动发现（设计 §4.2）——
    # 下面这些是“发现能力”的配置；PRINTER_URI/LPR_HOST 在发现成功前作为回退地址。
    printer_mac: str = "00:20:6b:b6:78:54"          # 目标打印机 MAC = 唯一身份
    printer_scan_enabled: bool = True                # false = 完全静态回退
    printer_scan_subnet: str = "auto"                # auto = 按当前生效 IP 推导 /24
    printer_scan_port: int = 631
    printer_scan_timeout: float = 0.35
    printer_scan_concurrency: int = 128
    printer_scan_interval: int = 300                 # 周期巡检秒数，最低 60
    printer_snmp_community: str = "public"
    printer_snmp_timeout: float = 0.5

    model_config = {"env_prefix": "", "env_file": None}


# 模块级单例
settings = Settings()
