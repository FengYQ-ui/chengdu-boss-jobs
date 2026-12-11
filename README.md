# 成都岗位观察站

定时采集成都 BOSS 直聘公开岗位，并在本机页面展示。n8n 只负责到点触发，真正打开招聘页面的是本机已经登录的 Chrome。

## 目录

- `app/server.py`：采集服务和展示页，监听 `http://127.0.0.1:8765/`
- `app/index.html`：岗位清单页面
- `app/config.json`：关键词、求职类型、条数上限和定时
- `app/start.ps1`：启动采集服务
- `crawler/`：登录和列表采集所用的爬虫。浏览器登录数据在 `crawler/assets/chrome_user_data/`，不会提交到仓库
- `n8n/成都岗位自动采集（登录态）.json`：已在本机发布的三个节点工作流
- `data/`：运行后写入的岗位清单和状态，不提交

## 运行

1. 安装 Chrome，并安装 Python 3.11 以上。
2. 在仓库根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

3. 第一次需要本人登录。在仓库根目录执行：

```powershell
.\.venv\Scripts\python.exe crawler\scripts\boss_post_interactive.py --ensure-login
```

4. 启动页面：

```powershell
powershell -ExecutionPolicy Bypass -File .\app\start.ps1
```

浏览器打开 `http://127.0.0.1:8765/`。

## n8n

Docker 里的 n8n 容器名是 `n8n`，数据卷是 `n8n_data`。把 `n8n/成都岗位自动采集（登录态）.json` 导入后，确认时区是 `Asia/Shanghai`，再发布。

采集节点请求的是 `http://host.docker.internal:8765/collect`，请求头 `X-Job-Run: 1`。不要改成 `127.0.0.1`，容器里的这个地址不是本机采集服务。

在展示页上修改每天、每周或每月的时间后，服务会把同一个时间写进这条工作流的定时节点。写入时 n8n 会短暂停一下。

## 不包含的内容

仓库里没有 Chrome 登录态，也没有已经采集下来的岗位清单。换一台电脑需要重新登录。页面不展示发布时间，列表接口没有这个字段。
