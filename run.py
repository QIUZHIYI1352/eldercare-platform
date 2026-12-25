"""启动入口：python run.py 即可启动系统"""
import os
import uvicorn

if __name__ == "__main__":
    # 视觉层已从 print 改为 logging，入口处先配好本项目日志
    # （backend.main 的 lifespan 里还会再配一次，幂等）。
    from backend import logging_setup
    logging_setup.setup()
    uvicorn.run("backend.main:app", host=os.getenv("ELDERCARE_HOST") or os.getenv("APP_HOST", "127.0.0.1"),
                port=int(os.getenv("ELDERCARE_PORT", "8000")), reload=False, access_log=False)
