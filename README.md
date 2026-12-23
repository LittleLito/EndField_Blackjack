# EndField Blackjack（巫数乱斗决策模型）

为《终末地》小游戏「巫数乱斗」（4 人类 21 点博弈）做的抽牌/停牌决策模型，附带实机截图识别与自动点击工具。
规则见 [Rules.md](Rules.md)。决策核心为 C#（`csharp/EndField.Blackjack`），自动化部分为 Python（`automation/`）。

## 环境要求

- .NET 10 SDK
- Python 3.13

## 使用方法

### 实机自动决策（Windows）

前置条件：游戏窗口保持前台不最小化、分辨率 1280×720（简中），进入「训练模式」牌桌。**请确保窗口上没有任何遮挡，遮挡也包括OSD类悬浮窗（MSI AfterBurner等的监测显示），请在运行程序前关闭这类软件。**

### 一键启动（推荐）

直接双击项目根目录的 **`start.bat`**。它会：

1. 检查 .NET 10 SDK 与 Python 是否已安装；缺少时显示安装提示和下载地址，然后等待按键退出。
2. 使用（或首次自动创建）`automation\.venv`。若只有 Python 包缺失，自动从清华 TUNA PyPI 镜像安装 `automation\requirements.txt`（失败时改用阿里云镜像）。
3. 检查 C# 求解器；若预编译程序缺失，则用 .NET 10 SDK 构建。
4. 依赖完整后，调用 `automation\start_all.bat` 启动整套软件（隐藏管理员桥 + 跨轮自动决策 + 监视 GUI）。

只检查依赖而不启动可运行：`start.bat --check-only`。

### 手动启动（调试）

1. 手动准备 Python 环境（如果已准备好环境，可跳过）：

```powershell
cd automation
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
cd ..
```

2. 双击 **`automation/start_all.bat`**（或不想看到任何黑窗口就双击 `start_all.vbs`）。

### 注意事项
- `自动预测胜率`选项：打开后会自动采集牌局信息，预测抽牌和停牌胜率并给出建议决策；关闭后即不再采集。`自动点选决策`选项：打开后会依据预测胜率和建议决策，自动点击对应的“停牌”或“抽牌”；关闭后即不再点选。**关闭`自动预测胜率`会自动连带关闭`自动点选决策`**。
- 遇到**点数小结、巫术商店**时只等待，需人工点完后自动继续下一轮。
- 完整一局完成后，程序即停止。如果需要开新的一局，请关闭GUI并重新打开程序。
- **关闭 GUI 即自动停止全部后台进程**。
