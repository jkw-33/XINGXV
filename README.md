# XINGXV

XINGXV 是为桌面浏览器设计的单日步行规划器。目标是让用户用自然语言或表单安排事项，确认草稿后获得一条标明步行、等待与风险的推荐行程。

**当前为工程初始化版本。** 启动后可以检查 React 页面、Nginx 代理、FastAPI、PostgreSQL、pgvector 和默认校园记录。尚未开放注册登录、地图交互与行程规划。[校园参考底图](spaces/campus/reference.svg) 是自定义空间示意，不用于现场导航。

## 本地启动

安装 Docker 和 Compose v2。首次构建需联网获取镜像与依赖，无需单独安装 Node、Python、数据库或配置模型密钥。有仓库读取权限的用户可以执行以下命令。

```sh
git clone https://github.com/jkw-33/XINGXV.git
cd XINGXV
copy .env.example .env
# edit .env and fill SILICONFLOW_API_KEY
docker compose up -d --build
docker compose ps
```

打开 [本地运行检查](http://127.0.0.1:8080/)。[健康检查](http://127.0.0.1:8080/api/v1/health) 正常时返回 `{"status":"ok"}`。初始化容器 `credentials` 成功退出属于正常行为。查看故障日志可运行 `docker compose logs --tail=50 db api web`。

仅 Web 端口绑定回环地址。如遇端口占用，可参照 [.env.example](.env.example) 在仓库根目录的 `.env` 指定 `XINGXV_PORT` 并重新启动。同机部署多个副本时还需为每个副本设置不同的 `COMPOSE_PROJECT_NAME`，避免同名卷被共用。

运行 `docker compose down` 停止服务并保留数据。数据库和两组随机凭据使用配套的命名卷，备份与恢复时应一起处理。空库首次启动执行 [初始化 SQL](backend/init.sql)，已有数据库不会自动重放该脚本。

## 从哪里读起

- [产品需求与验收](docs/PRD.md)说明用户能做什么。
- [技术架构](docs/ARCH.md)说明各模块的责任和部署边界。
- [里程碑](docs/ROADMAP.md)记录负责人、阶段依赖和进度。
- 详细规则分为[空间](docs/spec/space.md)、[规划器](docs/spec/planner.md)、[数据与事务](docs/spec/database.md)、[接口](docs/spec/api.md)。
- 参与开发前先读[协作约定](AGENTS.md)。

## 后续交付目标

每套部署独立保存账户与数据。同一套部署内可以注册多个账户，共用校园，私人行程与记忆按账户隔离。模型配置可选，真实行程可能随用户发起的 AI 请求发送给所配置的服务。纯手动规划无需模型。

## 模型配置

模型服务统一使用硅基流动的 OpenAI 兼容接口。复制 \`.env.example\` 为 \`.env\`，只填写 \`SILICONFLOW_API_KEY\` 即可。默认模型已经写入配置，分别是 \`deepseek-ai/DeepSeek-V4-Flash\` 和 \`Qwen/Qwen3-Embedding-8B\`，向量维度为 4096。\`.env\` 不会提交到 Git。当前初始化页面不主动调用模型，后续 AI 功能会复用这些变量。
