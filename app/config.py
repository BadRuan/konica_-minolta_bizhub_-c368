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

    model_config = {"env_prefix": "", "env_file": None}


# 模块级单例
settings = Settings()
