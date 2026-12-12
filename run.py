"""启动入口：python run.py 即可启动系统"""
import uvicorn

if __name__ == "__main__":
    # 视觉层已从 print 改为 logging，入口处先配好本项目日志
    # （backend.main 的 lifespan 里还会再配一次，幂等）。
    from backend import logging_setup
    logging_setup.setup()
    # Bind locally by default. Put a TLS reverse proxy in front for remote access;
    # set APP_HOST=0.0.0.0 only for an explicitly trusted network setup.
    import os
    uvicorn.run("backend.main:app", host=os.environ.get("APP_HOST", "127.0.0.1"),
                port=8000, reload=False)
