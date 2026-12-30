# XINGXV

XINGXV 是为桌面浏览器设计的单日步行规划器。目标是让用户用自然语言或表单安排事项，确认草稿后获得一条标明步行、等待与风险的推荐行程。

**当前提供本机多用户账户和校园行程工作台。** 可注册、登录、刷新恢复会话、退出并查看服务状态。登录后可读取[校园快照和地点候选](docs/spec/api.md)，内置路网含 17 个地点，北门到主教学楼按 200 米、120 秒标定。工作台支持搜索地点、时间轴预演、草稿编辑、确认规划、历史版本回看、中途重排、逐项复核的对话提案和个人记忆候选审核。对话默认本地解析，只有用户单次勾选才向硅基流动发送必要内容。记忆在确认后按账户保存，支持搜索、停用、删除和可选语义检索。[校园参考底图](spaces/campus/reference.svg) 只用于对齐，不能用于现场导航。

## 本地启动

安装 Docker 和 Compose v2。首次构建需联网获取镜像与依赖，无需单独安装 Node、Python、数据库或配置模型密钥。有仓库读取权限的用户可以执行以下命令。

```sh
git clone --branch feature/campus-snapshots https://github.com/jkw-33/XINGXV.git
cd XINGXV
docker compose up -d --build
docker compose ps
```

打开 [本地运行检查](http://127.0.0.1:8080/)。[健康检查](http://127.0.0.1:8080/api/v1/health) 正常时返回 `{"status":"ok"}`。凭据、迁移及校园初始化容器 credentials、migrate、campus 成功退出属于正常行为。查看故障日志可运行 `docker compose logs --tail=50 db migrate campus api web`。

仅 Web 端口绑定回环地址。如遇端口占用，可参照 [.env.example](.env.example) 在仓库根目录的 `.env` 指定 `XINGXV_PORT` 并重新启动。同机部署多个副本时还需为每个副本设置不同的 `COMPOSE_PROJECT_NAME`，避免同名卷被共用。

运行 `docker compose down` 停止服务并保留数据。数据库和三组随机凭据使用配套的命名卷，备份与恢复时应一起处理。启动时运行[数据库迁移](backend/init.sql)，支持旧版仅含空间标识的数据卷，失败时阻止 API 启动。升级前备份现有数据。

## 本机联调检查

仅在无模型密钥的独立测试实例执行。以下命令使用宿主机 Python 和后端测试依赖，在指定端口创建两个随机测试账户并验证会话撤销及跨账户隔离。普通部署不需要这一步。

    python backend/tests/compose/check_accounts.py 8080

## 从哪里读起

- [产品需求与验收](docs/PRD.md)说明用户能做什么。
- [技术架构](docs/ARCH.md)说明各模块的责任和部署边界。
- [里程碑](docs/ROADMAP.md)记录负责人、阶段依赖和进度。
- 详细规则分为[空间](docs/spec/space.md)、[规划器](docs/spec/planner.md)、[数据与事务](docs/spec/database.md)、[接口](docs/spec/api.md)。
- 参与开发前先读[协作约定](AGENTS.md)。

## 数据与模型边界

每套部署独立保存账户与数据。同一套部署内可以注册多个账户，共用校园，私人行程与记忆按账户隔离。模型配置可选，真实行程可能随用户发起的 AI 请求发送给所配置的服务。纯手动规划无需模型。

## 模型配置

模型服务统一使用硅基流动的 OpenAI 兼容接口。复制 `.env.example` 为 `.env`，只填写 `SILICONFLOW_API_KEY` 即可。默认模型已经写入配置，分别是 `deepseek-ai/DeepSeek-V4-Flash` 和 `Qwen/Qwen3-Embedding-8B`，向量维度为 4096。`.env` 不会提交到 Git。配置检查只读取元数据，不会调用模型。检查配置请用 `docker compose config -q`，完整配置会展开密钥。工作台只有在对话、向量生成或语义检索中得到本次明确同意时才调用模型，手动规划和无密钥流程保持可用。

## 试用校园行程

1. 注册并进入工作台。初始地图是示例。打开「对话」，输入“09:59 出发，午饭去一食堂，不取件”。点击「本地解析」，逐项勾选差异，采纳到编辑器。保存草稿后仍需点击「确认并规划」。
2. 09:59 从北门出发赶不上 10:00 的课。把出发时间改为 09:58，重新保存并确认。预演只模拟步行和停留，不会记录实际到达。
3. 在「个人记忆」新建午饭地点候选，单独确认后采纳到草稿。文字偏好可检索，目前仅午饭地点偏好能改变模板行程。删除记忆会清理可检索副本，已生成的历史路线仍可回看。
4. 点击「中途重排」，核实下课位置和时间，确认已完成课程。复核剩余安排并再次确认，历史中会保留同一计划的旧版本。

当前桌面端以校园日模板为限，固定课程为 10:00 至 11:30，午饭和可选取件在 13:00 前结束。通用十项编辑、分时道路求解与完整的自然语言理解尚未提供。模板以外的手动事项可通过[草稿 API](docs/spec/api.md)提交。服务端支持最多十项。模型供应商在同一模型 ID 下更换版本时，可设置 `XINGXV_EMBEDDING_VERSION`，重新生成需要检索的向量。

## 复核集成环境

测试使用合成账户。准备宿主机 Python 3.12 和 `backend/requirements.txt` 中的依赖。以下为 POSIX shell 示例，使用独立项目、空环境文件和未占用的端口，清理命令仅用于本次创建的测试卷。

```sh
export SILICONFLOW_API_KEY=''
XINGXV_PORT=18084 docker compose --env-file /dev/null -p check-a up -d --build
XINGXV_PORT=18086 docker compose --env-file /dev/null -p check-b up -d --build
XINGXV_PORT=18085 docker compose --env-file /dev/null -p check-model -f compose.yaml -f backend/tests/compose/models.yaml up -d --build
# 等各实例 /api/v1/health 返回 ok
python backend/tests/compose/check_accounts.py 18084
python backend/tests/compose/check_manual.py 18084 18086
python backend/tests/compose/check_models.py 18085
docker compose --env-file /dev/null -p check-model -f compose.yaml -f backend/tests/compose/models.yaml down -v
docker compose --env-file /dev/null -p check-a down -v
docker compose --env-file /dev/null -p check-b down -v
```

模型测试覆盖文件需要 Compose 2.23.1 或以上。API 只能访问隔离网络中的模拟服务，验证 SDK 请求格式、提案复核、语义召回、偏好采纳、删除和旧版回看。该测试不能证明真实供应商可用或模型效果。Windows PowerShell 可将 `/dev/null` 替换为 `NUL`，并在启动前用 `$env:XINGXV_PORT='18084'` 等设置端口。
