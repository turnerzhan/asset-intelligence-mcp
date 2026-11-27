# Asset Intelligence MCP

通过本地 Python MCP 服务搜索 3D 模型、检查许可证、下载模型和依赖，并在 Blender 后台生成带署名的 `.blend`。Pinterest 用于查找视觉参考。

## 在 Codex 中运行

需要 Python 3.11 或更高版本。解压后在项目根目录运行。

Windows PowerShell

```powershell
py -3 -m venv .venv
& ./.venv/Scripts/python.exe -m pip install -e ".[test]"
& ./.venv/Scripts/python.exe -m asset_intelligence configure-codex
codex mcp list
```

macOS / Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m asset_intelligence configure-codex
codex mcp list
```

配置命令把当前虚拟环境的 Python 绝对路径写入 `$CODEX_HOME/config.toml` 或默认的 `~/.codex/config.toml`，保留其他服务器和文件中的注释。已有同名服务且路径不同，可加 `--replace` 更新。用 `--config /path/to/config.toml` 可以先生成临时配置。配置后打开新的 Codex 会话，调用 `source_status` 检查。直接运行 `python -m asset_intelligence serve` 时，服务通过 stdin/stdout 等待 MCP 请求。

Blender 未加入 PATH 时，可以给配置命令加 `--blender-executable "C:/path/to/blender.exe"`，将实际路径保存到这条 MCP 配置。

如果 Windows 找不到 `py`，可用已安装的 Python 3.11+ 的绝对路径执行 `& 'C:/path/to/python.exe' -m venv .venv`，然后继续执行安装和配置命令。

也可以手动合并以下配置，替换 Python 绝对路径。在 Windows TOML 中可使用正斜杠。

```toml
[mcp_servers.asset-intelligence]
command = "C:/path/to/asset-intelligence-mcp/.venv/Scripts/python.exe"
args = ["-m", "asset_intelligence", "serve"]
env_vars = ["ASSET_INTELLIGENCE_HOME", "BLENDER_EXECUTABLE", "SKETCHFAB_ACCESS_TOKEN", "PINTEREST_ACCESS_TOKEN", "ASSET_MAX_DOWNLOAD_MB", "ASSET_BLENDER_TIMEOUT"]
startup_timeout_sec = 20
tool_timeout_sec = 420
```

[Codex 官方 MCP 配置](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)

## 连接自己的账号

在本机终端中使用安装 MCP 时的同一个 Python 环境。装好后可以先用 Poly Haven、3DAssets.dev 和 Smithsonian 搜索、检查和下载模型。Sketchfab 的公开模型搜索也可直接使用。Pinterest 官方数据和 Sketchfab 授权下载分别使用你的账号授权。

### Pinterest

1. 登录你希望 MCP 使用的 Pinterest 商业账号。打开 **My apps**，选择你自己的应用并确认 Trial 或 Standard 访问权限有效。需要保留日常账号和商业账号区别时，以开发者页面当前所用账号为准。 [Pinterest 应用管理](https://developers.pinterest.com/apps/)
2. 做快速验证时，在应用的 **Configure → Generate Access Token** 中选择生产环境测试令牌。运行下方命令，在隐藏输入中粘贴令牌。可用 `--expires-at` 记录控制台显示的到期时间。 [Pinterest 官方测试令牌说明](https://developers.pinterest.com/docs/developer-tools/quickstart-tools/)

   ```bash
   python -m asset_intelligence connect pinterest --token
   python -m asset_intelligence check-account pinterest
   ```

3. 使用正式 OAuth 时，在自己的应用中登记 `http://localhost:53682/pinterest/callback`，准备 **App ID** 和 **App Secret**，然后运行 `python -m asset_intelligence connect pinterest`。程序打开 Pinterest 的授权页，并请求 `pins:read`、`boards:read` 和 `user_accounts:read`。终端显示官方接口返回的用户名及本人 Pin 列表检查结果，确认用户名正确后输入 `y` 保存。 [Pinterest OAuth 配置](https://developers.pinterest.com/docs/getting-started/set-up-authentication-and-authorization/)

Trial 测试令牌通常只对部分接口有效，24 小时后到期。`check-account pinterest` 同时验证账号身份和本人 Pin 列表。全站 Partner Search 需要单独获批。账户搜索受限时，MCP 可通过本人 Pin 列表在本机筛选。 [Pinterest 访问等级](https://developers.pinterest.com/docs/key-concepts/access-tiers/)

### Sketchfab

1. 从目标 Sketchfab 账号的个人资料页核对用户名。首次集成需要向 Sketchfab 登记 OAuth 应用，并提交应用名称、该用户名、**Authorization Code** 授权类型和本机回调 `http://127.0.0.1:48731/sketchfab/callback`。拿到该应用的 **Client ID** 与 **Client Secret** 后再运行 OAuth 命令。 [Sketchfab OAuth 应用注册](https://sketchfab.com/developers/oauth)
2. 运行 `python -m asset_intelligence connect sketchfab` 并在 Sketchfab 的官方页面登录、确认授权。已有该账号的官方 OAuth 访问令牌时，使用 `python -m asset_intelligence connect sketchfab --token` 从隐藏输入导入。终端会展示 `/v3/me` 核对出的用户名，输入 `y` 后保存。 [Sketchfab Download API 授权](https://sketchfab.com/developers/download-api/downloading-models)
3. 运行 `python -m asset_intelligence check-account sketchfab` 验证身份。用 `--model-id` 加上搜索结果里的 `sketchfab:…` 资产 ID 或其 32 位 UID，可以同时验证这一模型的官方下载资格。此检查只请求可用格式，不下载模型文件。 [Sketchfab 下载接口参考](https://docs.sketchfab.com/data-api/v3/index.html)

### 保存位置和故障定位

- `connect` 请求平台验证后才询问是否保存。平台登录密码和验证码在对应官网完成。终端隐藏输入只接收应用 Secret 或访问令牌。Windows 使用凭据管理器，macOS 使用钥匙串，Linux 使用已解锁的 Secret Service（如 GNOME Keyring）。回调只监听本机，成功或超时后结束。
- 服务启动时优先读取对应的环境变量，再从系统凭据存储读取有效令牌。在无钥匙串的环境，可通过启动 Codex 的本机环境注入 `PINTEREST_ACCESS_TOKEN` 或 `SKETCHFAB_ACCESS_TOKEN`。令牌值留在本机，不写入项目或共享的 Codex 配置。保存、更新或移除旧环境变量后，重新启动 MCP 服务并用 `check-account` 验证实际生效账号。
- `401` 时检查令牌有效期、应用与环境是否匹配，并用 `check-account` 确认具体失败的接口。`403` 时核对应用权限、OAuth scope 或模型可下载资格。回调失败时核对开发者控制台登记的完整地址，包括主机、端口和路径。若使用了不同的本机地址，可在 `connect` 中用 `--redirect-uri` 指定。

## 数据源与凭据

| 来源 | 搜索 | 下载 |
| --- | --- | --- |
| [Poly Haven](https://polyhaven.com/our-api) | 公开模型目录，按名称、标签、分类和描述匹配 | glTF / Blend，支持 1K、2K、4K（以条目为准），保留贴图与缓冲区依赖。Powered by Poly Haven |
| [3DAssets.dev](https://3dassets.dev/docs/api) | 公开 REST API，提供 AI 生成标记（如上游有提供） | GLB，使用官方 CDN |
| [Smithsonian 3D](https://3d-api.si.edu/api-docs/) | 公开 3D 文件搜索，按模型去重 | GLB，优先选择体积较小的 Download3D 文件 |
| [Sketchfab](https://sketchfab.com/developers/download-api/downloading-models) | 公开 Data API，限定可下载模型 | GLB / glTF 压缩包，需要用户 OAuth access token |
| [Pinterest](https://github.com/pinterest/pinterest-python-generated-api-client/blob/main/docs/SearchApi.md) | 官方 v5 API，支持 Partner Beta 和账户 Pin 搜索 | 返回参考链接、标题与可用预览地址 |

从启动 Codex 的环境继承以下变量。若在已经打开的桌面 Codex 之外更改变量，重启应用使其继承更新。安装和公开源搜索可直接运行。

| 变量 | 默认值或用途 |
| --- | --- |
| `ASSET_INTELLIGENCE_HOME` | `~/.asset-intelligence`，保存本地资产与导出 |
| `BLENDER_EXECUTABLE` | PATH 中的 `blender`，也可用 Blender 4.5 LTS 可执行文件绝对路径 |
| `SKETCHFAB_ACCESS_TOKEN` | [Sketchfab OAuth](https://sketchfab.com/developers/oauth) 用户访问令牌 |
| `PINTEREST_ACCESS_TOKEN` | Pinterest OAuth 用户访问令牌。账户 Pin 搜索需要相应读权限，例如 `pins:read` |
| `ASSET_MAX_DOWNLOAD_MB` | 默认 256 MiB，允许 1–4096。限制整个资产的下载体积和压缩包解压体积 |
| `ASSET_BLENDER_TIMEOUT` | 默认 240 秒，允许 10–3600。调大后同步调高 Codex 的工具超时 |

Pinterest 的 `auto` 模式首先请求 `GET /v5/search/partner/pins`。遇到权限相关或端点不可用状态时，依次尝试 `GET /v5/search/pins` 和 `GET /v5/pins`，后者列出令牌账户拥有的 Pin 并在本机按标题、描述和替代文本筛选。`scope` 分别为 `partner`、`account`、`account_list` 或 `browser`。`account_list` 每次筛选 API 返回的一页，`scanned_count` 给出该页读取数量，空匹配时也可能有下一页。令牌缺失或 API 无法完成时，可打开 `browser_url` 手动搜索，`api_errors` 提供状态。Beta 正常返回空列表时，该页仍标记为 `partner`。使用 `next_bookmark` 翻页时，请显式指定上一页的 `scope` 作为 `mode`。参考内容的许可证显示为 `UNKNOWN`。

## MCP 工具

| 工具 | 常用参数 |
| --- | --- |
| `source_status` | 查看凭据是否配置、库位置和 Blender 路径 |
| `search_assets` | `query`，可选 `sources`、`limit_per_source`、`purpose`、`share_adaptations` |
| `search_pinterest` | `query`，可选 `mode`、`limit`、`country_code`、`bookmark`。`limit` 适用于 Partner 结果数量及 `account_list` 的每页扫描数量，账户搜索按 API 返回完整一页 |
| `check_license` | `asset_id`、`purpose`、`share_adaptations` |
| `download_asset` | `asset_id`，可选 `purpose`、`share_adaptations`、`format`、`resolution` |
| `list_local_assets` | 可选 `source`、`query`、`limit`、`offset` |
| `get_local_asset` | `local_id`，默认 `verify=true` |
| `import_to_blender` | `local_id`，可选 `purpose`、`share_adaptations` |

可直接在 Codex 中发起以下请求。

> 用 asset-intelligence 搜索 wooden table，优先 Poly Haven。检查能否商用和分发改编版本，下载 1K glTF，再导入 Blender。给我模型出处、署名和 .blend 路径。

下载和导入默认以商业用途及允许分发改编版本检查。个人项目可传 `purpose="personal"`，仅本地编辑可传 `share_adaptations=false`。未知或冲突的许可证会阻止自动下载。CC BY、SA、NC、ND 限制在许可证对象中显示。下载刷新来源许可证，本地导入使用下载时保存的许可证快照。Poly Haven 使用其公开资产许可证，Smithsonian 使用 3D API 对 Download3D 文件声明的 Open Access 授权。涉及肖像、商标等第三方权利时，请结合原资产页核实。

本地仓库在 `library/<local_id>/`，包含模型、依赖、`manifest.json`、`ATTRIBUTION.txt`。相同版本重新下载会先校验已存文件并复用。导入以 Blender 后台进程生成新文件，路径在 `blender/`，贴图尽可能打包，署名存入 Blender 文本数据块 **Asset Intelligence - Attribution**。保留本地仓库的文件结构可继续单独使用原始 glTF 及贴图。

## 测试

虚拟环境激活后执行。离线测试使用模拟响应、临时资产库和真实 MCP stdio 子进程。

```bash
python -m pytest -q -m "not live"
```

联网测试会调用真实 API，并将模型下载到临时目录。安装 Blender 并设置 `BLENDER_EXECUTABLE` 后，联网测试会额外执行导入。设置 Pinterest 或 Sketchfab 访问令牌后，可启用相应授权测试。

```powershell
$env:ASSET_RUN_LIVE = "1"
$env:BLENDER_EXECUTABLE = "C:/Program Files/Blender Foundation/Blender 4.5/blender.exe"
& ./.venv/Scripts/python.exe -m pytest -q -m live -rs
```

```bash
ASSET_RUN_LIVE=1 BLENDER_EXECUTABLE=/path/to/blender python -m pytest -q -m live -rs
```

若 Pinterest 已授权 Partner Beta，可设置 `PINTEREST_EXPECT_SCOPE=partner` 将 Beta 成功设为联网测试断言。Sketchfab 下载测试默认从实时搜索中选取允许下载的小体积模型，也可用 `SKETCHFAB_TEST_ASSET_ID` 指定完整资产 ID。

### 版本验证

1.1.0 在 Windows 上通过 57 项离线测试和 12 项联网测试。两项公开源下载首次遇到连接超时，单独重试通过。验证覆盖 MCP stdio、公开源检索与下载、Blender 导入、真实 Pinterest Trial 账号核对和本人 Pin 列表。两家平台的 OAuth 令牌兑换使用模拟 HTTP 进行测试，本机回调使用实际的本地 HTTP 请求验证。Sketchfab 授权下载需要使用者自己的 OAuth 令牌完成验证。

## 许可证

项目代码采用 MIT 许可证。第三方模型、贴图和参考内容适用原平台和创作者提供的授权条款。 [MIT LICENSE](LICENSE)

