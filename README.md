# EndField Blackjack（巫数乱斗决策模型）

为《终末地》小游戏「巫数乱斗」（4 人类 21 点博弈）做的抽牌/停牌决策模型，附带实机截图识别与自动点击工具。
规则见 [Rules.md](Rules.md)。决策核心为 C#（`csharp/EndField.Blackjack`），自动化部分为 Python（`automation/`）。

## 环境要求

- .NET 10 SDK
- Python 3.13

## 使用方法

### 实机自动决策（Windows）

前置条件：游戏窗口保持前台不最小化、分辨率 1280×720（简中），进入「训练模式」牌桌。**请确保窗口上没有任何遮挡，遮挡也包括OSD类悬浮窗（MSI AfterBurner等的监测显示），请在运行程序前关闭这类软件。**

首次使用先准备 Python 环境：

```powershell
cd automation
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
cd ..
```

日常使用：双击 **`automation/start_all.bat`**（或不想看到任何黑窗口就双击 `start_all.vbs`）。

- 弹出 UAC 授权并允许后，会自动启动后台决策桥、跨轮自动决策和监视 GUI。
- 自动完成「抽牌 / 停牌」；遇到**点数小结、巫术商店**时只等待，需人工点完后自动继续下一轮。
- **关闭监视 GUI 即自动停止全部后台进程**。
