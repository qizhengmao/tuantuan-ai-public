# 第三方组件

本项目为独立开发的团团 AI 桌面助手，与微信或腾讯没有隶属关系。仓库未包含微信客户端、数据库口令、聊天数据或其他用户的设置。

## 前端资源

`web/vendor` 目录保留了随项目提供的库文件、来源、校验信息和许可证。

| 组件 | 版本 | 许可文件 |
| --- | --- | --- |
| Vue | 3.5.13 | [vue.LICENSE](web/vendor/vue.LICENSE) |
| Element Plus | 2.9.3 | [element-plus.LICENSE](web/vendor/element-plus.LICENSE) |
| Lucide | 0.468.0 | [lucide.LICENSE](web/vendor/lucide.LICENSE) |

可按 [manifest.json](web/vendor/manifest.json) 中列出的 SHA-256 校验文件。应用运行时从本机加载页面资源。

## 加密数据库

兼容加密库功能使用 [sqlcipher3](https://github.com/coleifer/sqlcipher3) 绑定和 [SQLCipher Community Edition](https://www.zetetic.net/sqlcipher/)。仓库中的[绑定许可](licenses/sqlcipher3.txt)和 [SQLCipher 许可](licenses/SQLCipher.txt)随桌面构建一同提供。Windows 和 macOS 的预编译依赖通过 Python 包管理器安装。

## 桌面和可选组件

- Windows 依赖见 [requirements-desktop.txt](requirements-desktop.txt) 和 [requirements.txt](requirements.txt)。桌面 UI 使用 pywebview、QtPy 及 PySide6。打包工具为 PyInstaller、Inno Setup。
- macOS 依赖见 [requirements-macos.txt](packaging/requirements-macos.txt)。窗口与辅助功能通过 pywebview 和 PyObjC 调用系统框架。交叉构建使用 python-build-standalone、Zig 和 go-macos-pkg。
- Cursor 连接器仅供源码用户按需安装 `cursor-sdk==0.1.7`。默认安装和桌面安装包均不包含该组件。
- 本机的可选媒体工具可使用本机安装的 FFmpeg 和语音识别组件。仓库未附带媒体工具可执行文件和语音模型。

各组件的许可由对应上游提供。构建发布包前应核对具体依赖版本、组件、许可及随包附带的声明。本仓库未指定对项目自有代码的额外开源许可。
