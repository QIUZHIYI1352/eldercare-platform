# Linux 云服务器部署指南（MySQL 版 · Docker 一键）

适用：腾讯云/阿里云等轻量 Linux 服务器（推荐 2核4G + Ubuntu 22.04）。
目标：通过 HTTPS 域名安全访问。应用端口只绑定本机回环地址，不直接暴露到公网。

## 一、买服务器时注意

1. 选 **Linux（Ubuntu 22.04）**，不要选 Windows（省授权费）。
2. 2核4G 起步（MediaPipe 识别 + MySQL 都要内存）；硬盘 40G 够用。
3. 带宽 3Mbps 以上即可（页面 + 单路视频流够用）。

## 二、开放端口（必须先做，否则外面连不上）

在云厂商控制台（安全组/防火墙）放行：

| 端口 | 用途 |
|---|---|
| 80 / 443 | HTTPS 反向代理 |
| 22 | SSH（默认已开） |

MySQL 3306 和应用 8000 **不要**对外开放；只有反向代理通过本机回环访问应用。

## 三、登录服务器并安装 Docker

SSH 登录后执行（Ubuntu）：

```bash
curl -fsSL https://get.docker.com | sh
sudo systemctl enable docker
```

## 四、上传代码

方式 A（推荐，需要本地先 push 到 GitHub）：

```bash
git clone https://github.com/QIUZHIYI1352/eldercare-platform.git
cd eldercare-platform
```

若仓库是私有的，clone 时需要 GitHub 用户名 + Personal Access Token（不是登录密码）。

方式 B（不依赖 GitHub）：本地把整个 `E:\eldercare-platform` 目录（去掉 `.git`、`data`、`models`）压缩，用 WinSCP 等工具上传到服务器，再解压。

## 五、配置密码并启动

在项目目录创建 `.env`：

```bash
cd eldercare-platform
cat > .env <<'EOF'
MYSQL_ROOT_PASSWORD=替换为强随机数据库密码
ADMIN_INITIAL_PASSWORD=替换为另一个至少12位的强随机管理员密码
EOF
```

启动（首次会自动建 MySQL、装依赖、下载识别模型，约 3~8 分钟）：

```bash
docker compose up -d --build
```

查看状态：

```bash
docker compose ps
docker compose logs -f web     # Ctrl+C 退出日志查看
```

看到 web 健康（healthy）后，可在服务器本机用 `http://127.0.0.1:8000` 检查服务。远程使用前配置 Nginx/Caddy HTTPS 反向代理，并通过 HTTPS 域名访问。管理员账号为 `admin`，密码是 `.env` 中的 `ADMIN_INITIAL_PASSWORD`。

## 六、日常操作

```bash
docker compose ps                          # 状态
docker compose logs -f web                 # 看日志
docker compose restart web                 # 重启 Web
docker compose down                        # 停止（数据保留）
docker compose up -d --build               # 更新代码后重启
docker compose exec mysql mysqldump -uroot -p"$MYSQL_ROOT_PASSWORD" eldercare > backup.sql   # 备份数据库
```

数据都在 Docker 卷 `mysql_data` 里，容器删了数据也不丢；备份请定期执行上面的 mysqldump。

## 七、摄像头（重要）

识别画面来自**服务器能访问的摄像头**：

- 云服务器没有本机摄像头，生产环境请接 RTSP 网络摄像头（海康/大华等），并配置：

```bash
docker compose --profile monitor up -d
```

启动前先改 `docker-compose.yml` 里 monitor 服务的 `MONITOR_SOURCE`（RTSP 地址）与 `MONITOR_PROCESS`（流程名）。

- 学员用自己的电脑摄像头练习是尚未开发的功能（需要浏览器端采集），当前必须站在服务器侧摄像头前练习。

## 八、以后更新代码

本地提交后：

```bash
git push
```

服务器上：

```bash
cd eldercare-platform
git pull
docker compose up -d --build
```

## 九、正式上线建议（以后再做）

- 买域名 + HTTPS（浏览器访问会提示不安全；以后学员用自己摄像头时 HTTPS 是必须）
- 关闭开放注册，账号统一由管理员创建
- 定期备份 MySQL（见第六节）
