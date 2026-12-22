using System.Text;

namespace EndField.Blackjack;

internal static class Program
{
    private static void Main(string[] args)
    {
        Console.OutputEncoding = Encoding.UTF8;
        ThreadPool.GetMinThreads(out _, out var ioThreads);
        ThreadPool.SetMinThreads(Environment.ProcessorCount, ioThreads);
        if (args.Length > 0 && args[0] == "decide")
        {
            string input;
            if (args.Length > 1)
            {
                input = File.ReadAllText(args[1]);
            }
            else
            {
                using var stdinReader = new StreamReader(
                    Console.OpenStandardInput(), new UTF8Encoding(false));
                input = stdinReader.ReadToEnd();
            }

            using var stdoutWriter = new StreamWriter(
                Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true };
            stdoutWriter.WriteLine(DecisionServer.Handle(input));
            return;
        }

        if (args.Length > 0 && args[0] == "serve")
        {
            // Console.In defaults to the Windows OEM code page when redirected, which
            // corrupts UTF-8 Chinese blessing names in JSON. Always read/write UTF-8.
            using var stdinReader = new StreamReader(
                Console.OpenStandardInput(), new UTF8Encoding(false));
            using var stdoutWriter = new StreamWriter(
                Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true };
            string? line;
            while ((line = stdinReader.ReadLine()) is not null)
            {
                if (string.IsNullOrWhiteSpace(line))
                {
                    continue;
                }

                stdoutWriter.WriteLine(DecisionServer.Handle(line));
            }

            return;
        }

        if (args.Length > 0 && args[0] == "bench")
        {
            Bench();
            return;
        }

        if (args.Length > 1 && args[0] == "verify")
        {
            Verify(args[1]);
            return;
        }

        if (args.Length > 1 && args[0] == "stats")
        {
            Stats(int.Parse(args[1]));
            return;
        }

        if (args.Length > 0 && args[0] == "sweep")
        {
            BlendSweep(
                args.Length > 1 ? int.Parse(args[1]) : 200,
                args.Length > 2 ? int.Parse(args[2]) : 6,
                args.Length > 3 ? args[3] : "0",
                args.Length > 4 ? double.Parse(args[4], System.Globalization.CultureInfo.InvariantCulture) : 0.0,
                args.Length > 5 ? double.Parse(args[5], System.Globalization.CultureInfo.InvariantCulture) : 1.0);
            return;
        }

        if (args.Length > 0 && args[0] == "profile")
        {
            Profile(
                args.Length > 1 ? int.Parse(args[1]) : 20,
                args.Length > 2 ? int.Parse(args[2]) : 6);
            return;
        }

        if (args.Length > 0 && args[0] == "surface")
        {
            CourageSurface(
                args.Length > 1 ? int.Parse(args[1]) : 200,
                args.Length > 2 ? int.Parse(args[2]) : 6);
            return;
        }

        if (args.Length > 1 && args[0] == "combo")
        {
            Combo(args);
            return;
        }

        if (args.Length > 1 && args[0] == "combine")
        {
            Combine(args);
            return;
        }

        // 环境变量 EFBJ_RANDOM_SUIT=1 时，模拟玩家获得祝福时随机选花色（默认取牌库多数花色）
        Simulation.RandomSuitChoice = Environment.GetEnvironmentVariable("EFBJ_RANDOM_SUIT") == "1";

        // 默认命令：dotnet run -- <局数> <轮数> [对手策略|all] [评测臂列表 strategy:courage,...] [种子基址]
        //   第 4 个参数给出时覆盖默认五个评测臂；列表最后一个必须是参照基线。
        //   第 5 个参数是种子基址（默认 0，即局号 0..局数-1）：本局种子 = 基址 + 局号，可用随机基址换一批独立种子。
        var games = args.Length > 0 ? int.Parse(args[0]) : 100;
        var rounds = args.Length > 1 ? int.Parse(args[1]) : 6;
        var opponent = args.Length > 2 && args[2] is not ("all" or "*") ? args[2] : null;
        if (args.Length > 3)
        {
            Simulation.Specs = args[3].Split(',', StringSplitOptions.RemoveEmptyEntries)
                .Select(item =>
                {
                    var parts = item.Split(':');
                    var courage = parts.Length > 1
                        ? double.Parse(parts[1], System.Globalization.CultureInfo.InvariantCulture)
                        : 0.0;
                    return (parts[0].Trim(), courage);
                })
                .ToArray();
        }

        // 第 5 个参数：整数 = 连续种子块（局 i 用 基址+i）；"random" = 每局独立随机抽一个种子
        var seedArg = args.Length > 4 ? args[4] : "0";
        int[] seeds;
        if (seedArg == "random")
        {
            seeds = new int[games];
            for (var i = 0; i < games; i++)
            {
                seeds[i] = System.Security.Cryptography.RandomNumberGenerator.GetInt32(int.MaxValue);
            }

            Console.WriteLine("每局独立随机种子：" + string.Join(",", seeds));
        }
        else
        {
            var seedBase = int.Parse(seedArg);
            Console.WriteLine($"种子基址 {seedBase}（局 i 用种子 {seedBase}+i，共 {games} 局）");
            seeds = Enumerable.Range(0, games).Select(i => seedBase + i).ToArray();
        }

        var data = Experiment(games, rounds, opponent, seeds);
        Report(data, rounds);
    }

    private sealed record CaseDto(
        string Kind,
        List<StateDto> View,
        Dictionary<string, List<EffectDto>> Effects,
        double Courage,
        ExpectedDto Expected);

    private sealed record StateDto(
        int Pid,
        List<int[]> Deck,
        int DeckCount,
        List<int[]> Hand,
        int Points,
        int Limit,
        int Extra,
        string Status,
        int SoftAces,
        bool GuardUsed,
        bool LimitUsed,
        int LimitTriggers);

    private sealed record EffectDto(string Name, List<int> Suits);

    private sealed record ExpectedDto(string Action, double ValueIfStand, double ValueIfDraw);

    private static Card ToCard(int[] values) => new(values[0], values[1], values[2], values[3]);

    /// <summary>用 Python 版导出的决策用例校验 C# 实现。</summary>
    private static void Verify(string path)
    {
        var options = new System.Text.Json.JsonSerializerOptions
        {
            PropertyNamingPolicy = System.Text.Json.JsonNamingPolicy.SnakeCaseLower,
        };
        var cases = System.Text.Json.JsonSerializer.Deserialize<List<CaseDto>>(
            File.ReadAllText(path), options)!;
        var failures = 0;
        for (var index = 0; index < cases.Count; index++)
        {
            var item = cases[index];
            var view = item.View.Select(state => new PlayerState(
                state.Pid,
                state.Deck.Select(ToCard).ToArray(),
                state.DeckCount,
                state.Hand.Select(ToCard).ToArray(),
                state.Points,
                state.Limit,
                state.Extra,
                Enum.Parse<Status>(state.Status, true),
                state.SoftAces,
                state.GuardUsed,
                state.LimitUsed,
                state.LimitTriggers)).ToArray();
            var effects = item.Effects.ToDictionary(
                entry => int.Parse(entry.Key),
                entry => entry.Value
                    .Select(dto => Blessings.Get(dto.Name) with { Suits = dto.Suits.ToArray() })
                    .ToArray());
            var decks = view.ToDictionary(state => state.Pid, state => state.KnownDeck);
            string action;
            double standValue = 0.0;
            double drawValue = 0.0;
            if (item.Kind == "baseline")
            {
                var tree = TreeBuilder.Build(
                    view[0], new VisibleOnlyModel(), view, view[0].DeckCount <= Solver.ExactDeckSize);
                var policy = Baseline.BuildPolicy(view[0], tree, view, item.Courage);
                action = policy.DrawProb(tree.RootIndex) > 0.5 ? "draw" : "stand";
            }
            else
            {
                var model = new KnownEffectsModel(effects, decks);
                var decision = Solver.Recommend(view, 0, model);
                action = decision.Action;
                standValue = decision.ValueIfStand;
                drawValue = decision.ValueIfDraw;
            }

            var actionOk = action == item.Expected.Action;
            var standOk = item.Kind == "baseline" || Math.Abs(standValue - item.Expected.ValueIfStand) < 1e-9;
            var drawOk = item.Kind == "baseline" || Math.Abs(drawValue - item.Expected.ValueIfDraw) < 1e-9;
            if (actionOk && standOk && drawOk)
            {
                continue;
            }

            failures++;
            Console.WriteLine(
                $"用例 {index}（{item.Kind}）不一致：动作 C#={action} / 规格={item.Expected.Action}；"
                + $"停牌 {standValue:F9} / {item.Expected.ValueIfStand:F9}；"
                + $"抽牌 {drawValue:F9} / {item.Expected.ValueIfDraw:F9}");
        }

        Console.WriteLine($"差分校验：{cases.Count - failures}/{cases.Count} 个用例与 Python 规格一致");
    }

    /// <summary>对局流程的聚合指标，用于和 Python 版对照。</summary>
    private static void Stats(int games)
    {
        long rounds = 0;
        long deck = 0;
        long blessings = 0;
        long enchanted = 0;
        Simulation.RoundObserver = players =>
        {
            Interlocked.Increment(ref rounds);
            foreach (var player in players)
            {
                Interlocked.Add(ref deck, player.Deck.Count);
                Interlocked.Add(ref blessings, player.Effects.Count);
                Interlocked.Add(ref enchanted, player.Deck.Count(card => card.Enchant >= 0));
            }
        };

        var specs = Simulation.Specs;
        var line = new List<(string, double)>
        {
            specs[0], specs[^1], specs[^1], specs[^1],
        };
        Parallel.For(0, games, game => Simulation.SimulateGame(game, line, 6));
        Simulation.RoundObserver = null;
        Console.WriteLine(
            $"{{\"rounds\": {rounds}, \"deck_per_player_round\": {deck / (double)(rounds * 4):F4}, "
            + $"\"blessings_per_player_round\": {blessings / (double)(rounds * 4):F4}, "
            + $"\"enchanted_per_player_round\": {enchanted / (double)(rounds * 4):F4}}}");
    }

    /// <summary>各阶段耗时占比：建树 vs 不动点迭代。</summary>
    private static void Bench()
    {
        var rng = new Random(7);
        var players = new List<Player>();
        for (var pid = 0; pid < 4; pid++)
        {
            var player = new Player { Pid = pid, Strategy = "model", Courage = 0.0 };
            for (var index = 0; index < 12; index++)
            {
                player.Deck.Add(new Card(rng.Next(13), rng.Next(4)));
            }

            players.Add(player);
        }

        var view = players
            .Select(player => new PlayerState(
                player.Pid, player.Deck.ToArray(), player.Deck.Count, Array.Empty<Card>(),
                0, 21, 0, Status.Active, 0))
            .ToArray();
        var model = new KnownEffectsModel(
            players.ToDictionary(player => player.Pid, _ => Array.Empty<Blessing>()),
            players.ToDictionary(player => player.Pid, player => player.Deck.ToArray()));

        var watch = System.Diagnostics.Stopwatch.StartNew();
        var trees = view.ToDictionary(
            player => player.Pid,
            player => TreeBuilder.Build(player, model, view, player.DeckCount <= Solver.ExactDeckSize));
        var buildTime = watch.Elapsed;
        Console.WriteLine($"建树 4 棵：{buildTime.TotalMilliseconds:F1}ms，节点数 " +
            string.Join(",", trees.Values.Select(tree => tree.Nodes.Count)));

        watch.Restart();
        var allocatedBefore = GC.GetAllocatedBytesForCurrentThread();
        var solution = Solver.Solve(view, model, 30);
        var allocated = GC.GetAllocatedBytesForCurrentThread() - allocatedBefore;
        Console.WriteLine($"完整 solve（30 轮迭代）：{watch.Elapsed.TotalMilliseconds:F1}ms，" +
            $"迭代 {solution.Iterations}，{(solution.Converged ? "收敛" : "未收敛")}，" +
            $"分配 {allocated / 1024.0 / 1024.0:F2}MB");

        watch.Restart();
        var decision = Solver.Recommend(view, 0, model);
        Console.WriteLine($"Recommend（含条件重解）：{watch.Elapsed.TotalMilliseconds:F1}ms，" +
            $"建议 {decision.Action}（停 {decision.ValueIfStand:F4} / 抽 {decision.ValueIfDraw:F4}）");

        watch.Restart();
        for (var index = 0; index < 10; index++)
        {
            foreach (var player in view)
            {
                var others = view.Where(other => other.Pid != player.Pid)
                    .Select(other => solution.Distributions[other.Pid]).ToArray();
                Solver.BestResponse(player, trees[player.Pid], others);
            }
        }

        Console.WriteLine($"10 次 × 4 人最优响应：{watch.Elapsed.TotalMilliseconds:F1}ms");
    }

    private static Dictionary<(int Mine, int Theirs), (double[][] Shares, double[][] Utilities, double?[][] Predictions)>
        Experiment(int games, int rounds, string? opponentFilter = null, int[]? seeds = null)
    {
        seeds ??= Enumerable.Range(0, games).ToArray();
        var specs = Simulation.Specs;
        var opponentSpecs = opponentFilter is null
            ? Enumerable.Range(0, specs.Length).ToArray()
            : Enumerable.Range(0, specs.Length).Where(index => specs[index].Strategy == opponentFilter).ToArray();
        var data = new Dictionary<(int, int), (double[][] Shares, double[][] Utilities, double?[][] Predictions)>();
        foreach (var mine in Enumerable.Range(0, specs.Length))
        {
            foreach (var theirs in opponentSpecs)
            {
                var shares = new double[games][];
                var utilities = new double[games][];
                var predictions = new double?[games][];
                Parallel.For(0, games, game =>
                {
                    var line = new List<(string, double)>
                    {
                        specs[mine], specs[theirs], specs[theirs], specs[theirs],
                    };
                    var roundPredictions = new List<double?>();
                    var roundUtilities = new List<double>();
                    shares[game] = Simulation.SimulateGame(
                        seeds[game], line, rounds, roundPredictions, null, roundUtilities).ToArray();
                    utilities[game] = roundUtilities.ToArray();
                    predictions[game] = roundPredictions.ToArray();
                });

                data[(mine, theirs)] = (shares, utilities, predictions);
                var means = Enumerable.Range(0, rounds)
                    .Select(index => shares.Average(game => game[index]))
                    .ToArray();
                var utilityMeans = Enumerable.Range(0, rounds)
                    .Select(index => utilities.Average(game => game[index]))
                    .ToArray();
                Console.WriteLine(
                    $"玩家={Simulation.SpecLabel(specs[mine]),-10} 对手={Simulation.SpecLabel(specs[theirs]),-10} "
                    + string.Join("  ", means.Select((value, index) => $"第{index + 1}轮 {value,6:P1}")));
                Console.WriteLine(
                    new string(' ', 22)
                    + string.Join("  ", utilityMeans.Select((value, index) => $"第{index + 1}轮 {value,6:F3}")));
            }
        }

        return data;
    }

    /// <summary>预测胜率 vs 实际获胜份额：均值偏差、Brier 分数与分箱可靠性表。</summary>
    private static void CalibrationReport(List<(double Predicted, double Realized)> pairs, int bins = 5)
    {
        var predicted = pairs.Average(item => item.Predicted);
        var realized = pairs.Average(item => item.Realized);
        var brier = pairs.Average(item => (item.Predicted - item.Realized) * (item.Predicted - item.Realized));
        Console.WriteLine(
            $"  样本 {pairs.Count}  预测均值 {predicted,7:P2}  实际均值 {realized,7:P2}  "
            + $"偏差 {predicted - realized,+7:P2}  Brier {brier:F4}");
        Console.WriteLine("  预测区间      样本   预测均值   实际均值");
        for (var index = 0; index < bins; index++)
        {
            var low = index / (double)bins;
            var high = (index + 1) / (double)bins;
            var bucket = pairs
                .Where(item => (item.Predicted >= low && item.Predicted < high)
                    || (index == bins - 1 && item.Predicted >= high))
                .ToList();
            if (bucket.Count == 0)
            {
                continue;
            }

            Console.WriteLine(
                $"  [{low:F1},{high:F1})  {bucket.Count,5}   "
                + $"{bucket.Average(item => item.Predicted),8:P2}   {bucket.Average(item => item.Realized),8:P2}");
        }
    }

    /// <summary>按轮次分解的预测校准：看多轮次下预测是否仍然可靠。</summary>
    private static void CalibrationByRound(double[][] shares, double?[][] predictions, int rounds)
    {
        Console.WriteLine("  按轮次：");
        Console.WriteLine("  轮次   样本   预测均值   实际均值   偏差     Brier");
        for (var index = 0; index < rounds; index++)
        {
            var pairs = new List<(double Predicted, double Realized)>();
            for (var game = 0; game < shares.Length; game++)
            {
                if (predictions[game][index] is { } prediction)
                {
                    pairs.Add((prediction, shares[game][index]));
                }
            }

            if (pairs.Count == 0)
            {
                continue;
            }

            var predicted = pairs.Average(item => item.Predicted);
            var realized = pairs.Average(item => item.Realized);
            var brier = pairs.Average(item => (item.Predicted - item.Realized) * (item.Predicted - item.Realized));
            Console.WriteLine(
                $"  {index + 1,4}  {pairs.Count,5}   {predicted,8:P2}   {realized,8:P2}  "
                + $"{predicted - realized,+7:P2}  {brier:F4}");
        }
    }

    private static void Report(
        Dictionary<(int Mine, int Theirs), (double[][] Shares, double[][] Utilities, double?[][] Predictions)> data,
        int rounds)
    {
        var specs = Simulation.Specs;
        var games = data.Values.First().Shares.Length;
        var baseline = specs.Length - 1;
        var opponentSpecs = data.Keys.Select(key => key.Theirs).Distinct().OrderBy(index => index).ToArray();
        Console.WriteLine($"\n== 配对差值显著性检验（{games} 局，* 表示 5% 水平显著）==");
        foreach (var theirs in opponentSpecs)
        {
            foreach (var metric in new[] { (Label: "获胜份额", Utility: false), (Label: "名次效用", Utility: true) })
            {
                double[][] Pick(int mine) =>
                    metric.Utility ? data[(mine, theirs)].Utilities : data[(mine, theirs)].Shares;
                Console.WriteLine($"\n对手={Simulation.SpecLabel(specs[theirs])}  指标={metric.Label}");
                foreach (var mine in Enumerable.Range(0, specs.Length - 1))
                {
                    var mineValues = Pick(mine);
                    var baseValues = Pick(baseline);
                    var perRound = Enumerable.Range(0, rounds).Select(index =>
                    {
                        var diffs = Enumerable.Range(0, games)
                            .Select(game => mineValues[game][index] - baseValues[game][index])
                            .ToArray();
                        return Summarize(diffs, metric.Utility);
                    });
                    Console.WriteLine(
                        $"  {Simulation.SpecLabel(specs[mine])}−基线 逐轮: " + string.Join("  ", perRound));
                    var overall = Enumerable.Range(0, games)
                        .Select(game => Enumerable.Range(0, rounds)
                            .Average(index => mineValues[game][index] - baseValues[game][index]))
                        .ToArray();
                    Console.WriteLine(
                        $"  {Simulation.SpecLabel(specs[mine])}−基线 {rounds} 轮平均: {Summarize(overall, metric.Utility)}");
                }
            }
        }

        Console.WriteLine("\n== 预测校准（每轮首回合预测的获胜份额 vs 实际）==");
        foreach (var mine in Enumerable.Range(0, specs.Length - 1))
        {
            foreach (var theirs in opponentSpecs)
            {
                var (shares, _, predictions) = data[(mine, theirs)];
                var pairs = new List<(double Predicted, double Realized)>();
                for (var game = 0; game < games; game++)
                {
                    for (var index = 0; index < rounds; index++)
                    {
                        if (predictions[game][index] is { } prediction)
                        {
                            pairs.Add((prediction, shares[game][index]));
                        }
                    }
                }

                if (pairs.Count == 0)
                {
                    continue;
                }

                Console.WriteLine(
                    $"\n玩家={Simulation.SpecLabel(specs[mine])}  对手={Simulation.SpecLabel(specs[theirs])}");
                CalibrationReport(pairs);
                CalibrationByRound(shares, predictions, rounds);
            }
        }
    }

    /// <summary>固定混合臂的 λ 扫描：λ=1 是纯均衡口径，λ=0 是纯基线(c=0.5)口径。seedArg 可为整数基址、random 或 @种子文件。</summary>
    private static void BlendSweep(
        int games, int rounds, string seedArg = "0", double lambdaMin = 0.0, double lambdaMax = 1.0)
    {
        int[] seeds;
        if (seedArg.StartsWith("@"))
        {
            var rawSeeds = File.ReadAllText(seedArg[1..]);
            seeds = rawSeeds
                .Split(new[] { ',', ' ', '\t', '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries)
                .Select(int.Parse)
                .ToArray();
            if (seeds.Length != games)
            {
                throw new ArgumentException($"种子文件 {seedArg[1..]} 有 {seeds.Length} 个种子，应为 {games}");
            }

            Console.WriteLine("每局独立随机种子：" + string.Join(",", seeds));
        }
        else if (seedArg == "random")
        {
            seeds = new int[games];
            for (var i = 0; i < games; i++)
            {
                seeds[i] = System.Security.Cryptography.RandomNumberGenerator.GetInt32(int.MaxValue);
            }

            Console.WriteLine("每局独立随机种子：" + string.Join(",", seeds));
        }
        else
        {
            var seedBase = int.Parse(seedArg);
            Console.WriteLine($"种子基址 {seedBase}（局 i 用种子 {seedBase}+i，共 {games} 局）");
            seeds = Enumerable.Range(0, games).Select(i => seedBase + i).ToArray();
        }

        var opponent = ("baseline", 0.5);
        var baselineRows = RunArm(opponent, games, rounds, seeds);
        var baselineShare = baselineRows.Shares.Average(game => game.Average());
        Console.WriteLine($"{games} 局 × {rounds} 轮，对手=基线(c=0.5)，同局号配对；基线臂自身获胜份额 {baselineShare:P2}\n");
        Console.WriteLine("  λ     获胜份额   −基线(配对差)        预测均值  实际均值   偏差     Brier");
        var fromStep = Math.Clamp((int)Math.Round(lambdaMin * 10), 0, 10);
        var toStep = Math.Clamp((int)Math.Round(lambdaMax * 10), 0, 10);
        foreach (var step in Enumerable.Range(fromStep, Math.Max(0, toStep - fromStep + 1)))
        {
            var lambda = step / 10.0;
            var rows = RunArm(("blend", lambda), games, rounds, seeds);
            var share = rows.Shares.Average(game => game.Average());
            var diffs = Enumerable.Range(0, games)
                .Select(game => rows.Shares[game].Average() - baselineRows.Shares[game].Average())
                .ToArray();
            var mean = diffs.Average();
            var error = Math.Sqrt(diffs.Sum(value => (value - mean) * (value - mean)) / (games - 1) / games);
            var pairs = Enumerable.Range(0, games)
                .SelectMany(game => rows.Predictions[game]
                    .Select((prediction, index) => (prediction, rows.Shares[game][index]))
                    .Where(item => item.prediction.HasValue)
                    .Select(item => (item.prediction!.Value, item.Item2)))
                .ToArray();
            var predicted = pairs.Average(item => item.Item1);
            var realized = pairs.Average(item => item.Item2);
            var brier = pairs.Average(item => (item.Item1 - item.Item2) * (item.Item1 - item.Item2));
            var mark = Math.Abs(mean) > 1.96 * error ? "*" : " ";
            Console.WriteLine(
                $"  {lambda,3:F1}   {share,7:P2}   {mean,+7:P2}±{error:P2}{mark}   "
                + $"{predicted,7:P2}  {realized,7:P2}  {predicted - realized,+7:P2}  {brier:F4}");
        }
    }

    private static (double[][] Shares, double?[][] Predictions) RunArm(
        (string Strategy, double Courage) spec, int games, int rounds, int[] seeds)
    {
        var shares = new double[games][];
        var predictions = new double?[games][];
        Parallel.For(0, games, game =>
        {
            var line = new List<(string, double)> { spec, ("baseline", 0.5), ("baseline", 0.5), ("baseline", 0.5) };
            var roundPredictions = new List<double?>();
            shares[game] = Simulation.SimulateGame(seeds[game], line, rounds, roundPredictions).ToArray();
            predictions[game] = roundPredictions.ToArray();
        });

        return (shares, predictions);
    }

    /// <summary>单线程剖析：各臂的单局耗时，用来定位时间花在环境、求解还是条件重解上。</summary>
    private static void Profile(int games, int rounds)
    {
        var opponent = ("baseline", 0.5);
        Console.WriteLine($"单线程，{games} 局 × {rounds} 轮，对手=基线(c=0.5)\n");
        Console.WriteLine("  玩家臂            ms/局    相对基线臂");
        var baselineTime = 0.0;
        foreach (var (label, spec) in new[]
                 {
                     ("基线(c=0.5)", ("baseline", 0.5)),
                     ("模型", ("model", 0.0)),
                     ("Oracle", ("oracle", 0.0)),
                     ("固定混合(λ=0.5)", ("blend", 0.5)),
                     ("混合", ("mixture", 0.0)),
                 })
        {
            var watch = System.Diagnostics.Stopwatch.StartNew();
            for (var game = 0; game < games; game++)
            {
                Simulation.SimulateGame(
                    game, new List<(string, double)> { spec, opponent, opponent, opponent }, rounds);
            }

            var perGame = watch.Elapsed.TotalMilliseconds / games;
            if (label.StartsWith("基线"))
            {
                baselineTime = perGame;
            }

            Console.WriteLine($"  {label,-16} {perGame,7:F1}   {perGame / baselineTime,5:F2}×");
        }
    }

    /// <summary>
    /// 勇气值曲面：玩家与对手都用基线，双方勇气值各取 0–1 步进 0.1。
    /// 行=玩家 c、列=对手 c，每格 games 局 × rounds 轮的获胜份额均值；网格写入 courage_surface.csv。
    /// </summary>
    private static void CourageSurface(int games, int rounds)
    {
        var courages = Enumerable.Range(0, 11).Select(index => index / 10.0).ToArray();
        var grid = new double[courages.Length][];
        Console.WriteLine($"基线对基线，{games} 局 × {rounds} 轮；行=玩家 c，列=对手 c\n");
        Console.WriteLine("玩家c   " + string.Join(" ", courages.Select(value => $"c={value:F1} ")));
        for (var mine = 0; mine < courages.Length; mine++)
        {
            var row = new double[courages.Length];
            for (var theirs = 0; theirs < courages.Length; theirs++)
            {
                var playerCourage = courages[mine];
                var opponentCourage = courages[theirs];
                var totals = new double[games];
                Parallel.For(0, games, game =>
                {
                    var line = new List<(string, double)>
                    {
                        ("baseline", playerCourage),
                        ("baseline", opponentCourage),
                        ("baseline", opponentCourage),
                        ("baseline", opponentCourage),
                    };
                    totals[game] = Simulation.SimulateGame(game, line, rounds).Average();
                });
                row[theirs] = totals.Average();
            }

            grid[mine] = row;
            Console.WriteLine($"c={courages[mine]:F1}  " + string.Join(" ", row.Select(value => $"{value,6:P1}")));
        }

        var path = Path.Combine(Directory.GetCurrentDirectory(), "courage_surface.csv");
        File.WriteAllLines(path, grid.Select(row => string.Join(
            ",", row.Select(value => value.ToString("R", System.Globalization.CultureInfo.InvariantCulture)))));
        Console.WriteLine($"\n网格已写入 {path}（用 python tools/plot_surface.py <csv> <png> 画图）");
    }

    private sealed class SpecRecord
    {
        public string Strategy { get; set; } = "";
        public double Courage { get; set; }
        public string Label { get; set; } = "";
    }

    private sealed class ComboRecord
    {
        public SpecRecord Mine { get; set; } = new();
        public SpecRecord Theirs { get; set; } = new();
        public int Games { get; set; }
        public int Rounds { get; set; }
        public int[] Seeds { get; set; } = Array.Empty<int>();
        public double[][] Shares { get; set; } = Array.Empty<double[]>();
        public double[][] Utilities { get; set; } = Array.Empty<double[]>();
        public double?[][] Predictions { get; set; } = Array.Empty<double?[]>();
    }

    private static (string Strategy, double Courage) ParseSpec(string text)
    {
        var parts = text.Split(':');
        var courage = parts.Length > 1
            ? double.Parse(parts[1], System.Globalization.CultureInfo.InvariantCulture)
            : 0.0;
        return (parts[0].Trim(), courage);
    }

    private static int SpecRank(string strategy) => strategy switch
    {
        "blend" => 0,
        "oracle" => 1,
        _ => 2,
    };

    /// <summary>
    /// 单组合评测：combo &lt;mine&gt; &lt;theirs&gt; &lt;games&gt; &lt;rounds&gt; &lt;seedArg|random&gt; &lt;out.json&gt;
    /// 只跑 1 个（玩家臂 × 对手臂）组合并保存逐局 shares/utilities/predictions；
    /// 同一对手列的三个玩家臂用同一 seedArg（整数基址）即可在 combine 里做配对检验。
    /// </summary>
    private static void Combo(string[] args)
    {
        var mine = ParseSpec(args[1]);
        var theirs = ParseSpec(args[2]);
        var games = int.Parse(args[3]);
        var rounds = int.Parse(args[4]);
        var seedArg = args[5];
        var outPath = args[6];
        int[] seeds;
        if (seedArg.StartsWith("@"))
        {
            var rawSeeds = File.ReadAllText(seedArg[1..]);
            seeds = rawSeeds
                .Split(new[] { ',', ' ', '\t', '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries)
                .Select(int.Parse)
                .ToArray();
            if (seeds.Length != games)
            {
                throw new ArgumentException($"种子文件 {seedArg[1..]} 有 {seeds.Length} 个种子，应为 {games}");
            }

            Console.WriteLine("每局独立随机种子：" + string.Join(",", seeds));
        }
        else if (seedArg == "random")
        {
            seeds = new int[games];
            for (var i = 0; i < games; i++)
            {
                seeds[i] = System.Security.Cryptography.RandomNumberGenerator.GetInt32(int.MaxValue);
            }

            Console.WriteLine("每局独立随机种子：" + string.Join(",", seeds));
        }
        else
        {
            var seedBase = int.Parse(seedArg);
            Console.WriteLine($"种子基址 {seedBase}（局 i 用种子 {seedBase}+i，共 {games} 局）");
            seeds = Enumerable.Range(0, games).Select(i => seedBase + i).ToArray();
        }

        var shares = new double[games][];
        var utilities = new double[games][];
        var predictions = new double?[games][];
        var line = new List<(string, double)> { mine, theirs, theirs, theirs };
        var watch = System.Diagnostics.Stopwatch.StartNew();
        Parallel.For(0, games, game =>
        {
            var roundPredictions = new List<double?>();
            var roundUtilities = new List<double>();
            shares[game] = Simulation.SimulateGame(
                seeds[game], line, rounds, roundPredictions, null, roundUtilities).ToArray();
            utilities[game] = roundUtilities.ToArray();
            predictions[game] = roundPredictions.ToArray();
        });
        watch.Stop();
        var means = Enumerable.Range(0, rounds).Select(index => shares.Average(game => game[index])).ToArray();
        var utilityMeans = Enumerable.Range(0, rounds).Select(index => utilities.Average(game => game[index])).ToArray();
        Console.WriteLine(
            $"玩家={Simulation.SpecLabel(mine),-10} 对手={Simulation.SpecLabel(theirs),-10} "
            + string.Join("  ", means.Select((value, index) => $"第{index + 1}轮 {value,6:P1}")));
        Console.WriteLine(
            new string(' ', 22)
            + string.Join("  ", utilityMeans.Select((value, index) => $"第{index + 1}轮 {value,6:F3}")));
        Console.WriteLine($"耗时 {watch.Elapsed.TotalSeconds:F1}s（{games} 局 × {rounds} 轮）");

        var pairs = new List<(double Predicted, double Realized)>();
        for (var game = 0; game < games; game++)
        {
            for (var index = 0; index < rounds; index++)
            {
                if (predictions[game][index] is { } prediction)
                {
                    pairs.Add((prediction, shares[game][index]));
                }
            }
        }

        if (pairs.Count > 0)
        {
            Console.WriteLine($"\n玩家={Simulation.SpecLabel(mine)}  对手={Simulation.SpecLabel(theirs)}");
            CalibrationReport(pairs);
            CalibrationByRound(shares, predictions, rounds);
        }

        var dto = new ComboRecord
        {
            Mine = new SpecRecord { Strategy = mine.Item1, Courage = mine.Item2, Label = Simulation.SpecLabel(mine) },
            Theirs = new SpecRecord { Strategy = theirs.Item1, Courage = theirs.Item2, Label = Simulation.SpecLabel(theirs) },
            Games = games,
            Rounds = rounds,
            Seeds = seeds,
            Shares = shares,
            Utilities = utilities,
            Predictions = predictions,
        };
        var options = new System.Text.Json.JsonSerializerOptions
        {
            PropertyNamingPolicy = System.Text.Json.JsonNamingPolicy.CamelCase,
            Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
        };
        File.WriteAllText(
            outPath, System.Text.Json.JsonSerializer.Serialize(dto, options), new System.Text.UTF8Encoding(false));
        Console.WriteLine($"已写入 {outPath}");
    }

    /// <summary>
    /// 合并按组合分次跑出的 JSON：combine &lt;out.txt&gt; &lt;combo1.json&gt; ... &lt;combo9.json&gt;
    /// 输出布局与整包运行时 Report 一致（份额/效用行 + 逐对手列配对检验 + 预测校准），
    /// 可直接交给 tools/plot_eval.py 与 tools/plot_round_compare.py。
    /// </summary>
    private static void Combine(string[] args)
    {
        var outPath = args[1];
        var options = new System.Text.Json.JsonSerializerOptions { PropertyNameCaseInsensitive = true };
        var records = args.Skip(2)
            .Select(path => System.Text.Json.JsonSerializer.Deserialize<ComboRecord>(File.ReadAllText(path), options)!)
            .ToList();
        var rounds = records[0].Rounds;
        var games = records[0].Games;
        var groups = records
            .GroupBy(r => (r.Theirs.Strategy, r.Theirs.Courage, r.Theirs.Label))
            .OrderBy(g => SpecRank(g.Key.Strategy))
            .Select(g => g.OrderBy(r => SpecRank(r.Mine.Strategy)).ToList())
            .ToList();
        var stdout = Console.Out;
        using var writer = new StreamWriter(outPath, false, new System.Text.UTF8Encoding(false)) { AutoFlush = true };
        Console.SetOut(writer);
        try
        {
            foreach (var combos in groups)
            {
                var seeds = combos[0].Seeds;
                foreach (var combo in combos.Skip(1))
                {
                    if (!combo.Seeds.SequenceEqual(seeds))
                    {
                        throw new InvalidOperationException(
                            $"对手={combos[0].Theirs.Label} 的组合种子不一致，无法做配对检验");
                    }
                }

                Console.WriteLine("每局独立随机种子：" + string.Join(",", seeds));
                foreach (var combo in combos)
                {
                    var means = Enumerable.Range(0, rounds)
                        .Select(index => combo.Shares.Average(game => game[index])).ToArray();
                    var utilityMeans = Enumerable.Range(0, rounds)
                        .Select(index => combo.Utilities.Average(game => game[index])).ToArray();
                    Console.WriteLine(
                        $"玩家={combo.Mine.Label,-10} 对手={combo.Theirs.Label,-10} "
                        + string.Join("  ", means.Select((value, index) => $"第{index + 1}轮 {value,6:P1}")));
                    Console.WriteLine(
                        new string(' ', 22)
                        + string.Join("  ", utilityMeans.Select((value, index) => $"第{index + 1}轮 {value,6:F3}")));
                }
            }

            Console.WriteLine($"\n== 配对差值显著性检验（{games} 局，* 表示 5% 水平显著）==");
            foreach (var combos in groups)
            {
                var baseline = combos.Last();
                foreach (var metric in new[] { (Label: "获胜份额", Utility: false), (Label: "名次效用", Utility: true) })
                {
                    double[][] Pick(ComboRecord combo) => metric.Utility ? combo.Utilities : combo.Shares;
                    Console.WriteLine($"\n对手={combos[0].Theirs.Label}  指标={metric.Label}");
                    foreach (var combo in combos)
                    {
                        if (ReferenceEquals(combo, baseline))
                        {
                            continue;
                        }

                        var mineValues = Pick(combo);
                        var baseValues = Pick(baseline);
                        var perRound = Enumerable.Range(0, rounds).Select(index =>
                        {
                            var diffs = Enumerable.Range(0, games)
                                .Select(game => mineValues[game][index] - baseValues[game][index])
                                .ToArray();
                            return Summarize(diffs, metric.Utility);
                        });
                        Console.WriteLine($"  {combo.Mine.Label}−基线 逐轮: " + string.Join("  ", perRound));
                        var overall = Enumerable.Range(0, games)
                            .Select(game => Enumerable.Range(0, rounds)
                                .Average(index => mineValues[game][index] - baseValues[game][index]))
                            .ToArray();
                        Console.WriteLine(
                            $"  {combo.Mine.Label}−基线 {rounds} 轮平均: {Summarize(overall, metric.Utility)}");
                    }
                }
            }

            Console.WriteLine("\n== 预测校准（每轮首回合预测的获胜份额 vs 实际）==");
            foreach (var combos in groups)
            {
                foreach (var combo in combos)
                {
                    var pairs = new List<(double Predicted, double Realized)>();
                    for (var game = 0; game < games; game++)
                    {
                        for (var index = 0; index < rounds; index++)
                        {
                            if (combo.Predictions[game][index] is { } prediction)
                            {
                                pairs.Add((prediction, combo.Shares[game][index]));
                            }
                        }
                    }

                    if (pairs.Count == 0)
                    {
                        continue;
                    }

                    Console.WriteLine($"\n玩家={combo.Mine.Label}  对手={combo.Theirs.Label}");
                    CalibrationReport(pairs);
                    CalibrationByRound(combo.Shares, combo.Predictions, rounds);
                }
            }
        }
        finally
        {
            Console.SetOut(stdout);
        }

        Console.WriteLine($"已合并 {records.Count} 个组合 → {outPath}");
    }

    private static string Summarize(double[] values, bool utility)
    {
        var mean = values.Average();
        var variance = values.Length > 1
            ? values.Sum(value => (value - mean) * (value - mean)) / (values.Length - 1)
            : 0.0;
        var error = Math.Sqrt(variance / values.Length);
        var mark = Math.Abs(mean) > 1.96 * error ? "*" : " ";
        return utility ? $"{mean,+7:F3}±{error:F3}{mark}" : $"{mean,+7:P2}±{error:P2}{mark}";
    }
}
