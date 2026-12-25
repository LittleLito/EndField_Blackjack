namespace EndField.Blackjack;

public sealed class Player
{
    public required int Pid { get; init; }

    /// <summary>"model"、"mixture"、"blend"、"oracle" 或 "baseline"。</summary>
    public required string Strategy { get; init; }

    public required double Courage { get; init; }

    public List<Blessing> Effects { get; } = new();

    public List<Card> Deck { get; } = new();

    public int BonusLimit { get; set; }

    public int BonusExtra { get; set; }

    public double Radish { get; set; } = 10.0;

    public double Gold { get; set; }

    /// <summary>混合臂维护的对手模型后验。</summary>
    public Dictionary<int, OpponentBelief> Beliefs { get; } = new();
}

public sealed record RoundStats(bool Busted, int? Score, int Draws, double Utility);

/// <summary>多轮对局引擎：牌库与效果全员可见，轮次之间是商店（祝福与卡包）。</summary>
public static class Simulation
{
    public const int SolveIterations = 30;

    /// <summary>单轮抽牌次数上限（模拟器保险）：裁军 + 一即为三 且牌库全是 3 点临时牌时点数恒为 9、
    /// 显示爆牌概率恒为 0，基线会一直抽下去（模型平局时会停牌）。正常对局远到不了这个数。</summary>
    public const int MaxDrawsPerRound = 30;

    /// <summary>每轮开始时的观察钩子（仅用于统计与校验）。</summary>
    public static Action<List<Player>>? RoundObserver;

    /// <summary>评测臂；最后一个必须是参照基线（报告里"--基线"的配对差按它算）。可用命令行覆盖。</summary>
    public static (string Strategy, double Courage)[] Specs =
        { ("model", 0.0), ("mixture", 0.0), ("blend", 0.5), ("oracle", 0.0), ("baseline", 0.5) };

    /// <summary>固定混合臂里基线分量的勇气值（基线模型默认 c=0.5：勇气值曲面重扫里对手 c=0.5~0.6 最强、玩家 0.4~0.6 最优）。</summary>
    public const double BlendCourage = 0.5;

    /// <summary>商店资源概率按位次档索引：0~3 = 第 1~4 名，4 = 爆牌。</summary>
    private static readonly double[] ResourceGate = { 0.9, 0.8, 0.7, 0.6, 0.5 };

    private static readonly double[] BlessingGateOpen = { 0.9, 0.8, 0.7, 0.6, 0.5 };

    private static readonly double[] BlessingGateFull = { 0.6, 0.5, 0.4, 0.3, 0.2 };

    private static readonly double[] DeckChangeGate = { 0.8, 0.7, 0.6, 0.5, 0.4 };

    private static readonly double[] BlessingCount = { 0.3, 0.5, 0.2 };

    private static readonly double[] DeckChangeCount = { 0.1, 0.4, 0.4, 0.1 };

    private static readonly string[] Packs =
    {
        "小牌牌包", "大牌牌包", "肖像牌牌包", "红桃牌牌包", "方片牌牌包", "黑桃牌牌包", "梅花牌牌包",
        "附术牌牌包", "随机变化", "花色变化", "附术变化",
    };

    private static readonly Dictionary<string, int> PackSuits = new()
    {
        ["红桃牌牌包"] = 1, ["方片牌牌包"] = 3, ["黑桃牌牌包"] = 0, ["梅花牌牌包"] = 2,
    };

    private static readonly string[] ChangePool =
    {
        "变7", "变A", "变S", "变H", "变C", "变D",
        "附术·多彩", "附术·黄金", "附术·回溯", "附术·王国", "删除",
    };

    private static readonly Dictionary<int, (int Gold, int Loss)[]> Rewards = new()
    {
        [1] = new[] { (6, 0), (5, 1), (4, 1), (4, 1), (3, 1) },
        [2] = new[] { (6, 0), (5, 2), (4, 2), (4, 2), (3, 2) },
        [3] = new[] { (6, 0), (5, 2), (4, 2), (4, 2), (3, 2) },
        [4] = new[] { (6, 0), (5, 3), (4, 3), (4, 3), (3, 3) },
        [5] = new[] { (6, 0), (5, 3), (4, 3), (4, 3), (3, 3) },
        [6] = new[] { (8, 0), (7, 3), (6, 3), (6, 3), (5, 3) },
        [7] = new[] { (9, 0), (8, 3), (7, 3), (7, 3), (6, 3) },
    };

    private static readonly (int Gold, int Loss)[] LastRewards =
        { (10, 0), (9, 3), (8, 3), (8, 3), (7, 3) };

    /// <summary>规则结算表：第 1~4 名与"未列名次"（爆牌）各自的 (金块, 扣萝卜点)。</summary>
    public static (int Gold, int Loss)[] RoundRewards(int roundIndex) =>
        Rewards.TryGetValue(roundIndex, out var value) ? value : LastRewards;

    /// <summary>每点萝卜点折算成的金块数：把"再活一轮"的平均收入摊到剩余萝卜点上。</summary>
    public static double RadishShadow(Player player, (int Gold, int Loss)[] rewards) =>
        rewards.Take(4).Sum(item => item.Gold) / 4.0 / Math.Max(1.0, player.Radish);

    /// <summary>按结算分发放 (金块, 扣萝卜点)；并列按所占名次区间取平均，爆牌归入"未列名次"。</summary>
    public static Dictionary<int, (double Gold, double Loss)> SettleRewards(
        Dictionary<int, int?> scores, (int Gold, int Loss)[] rewards)
    {
        var grants = new Dictionary<int, (double Gold, double Loss)>();
        foreach (var (pid, score) in scores)
        {
            if (score is null)
            {
                grants[pid] = (rewards[4].Gold, rewards[4].Loss);
                continue;
            }

            var others = scores.Where(item => item.Key != pid && item.Value.HasValue)
                .Select(item => item.Value!.Value).ToArray();
            var rank = others.Count(value => value > score.Value);
            var size = 1 + others.Count(value => value == score.Value);
            grants[pid] = (
                Enumerable.Range(rank, size).Sum(item => rewards[item].Gold) / (double)size,
                Enumerable.Range(rank, size).Sum(item => rewards[item].Loss) / (double)size);
        }

        return grants;
    }

    /// <summary>商店位次档：0~3 = 第 1~4 名（并列取所占名次区间的最高名次），4 = 爆牌。</summary>
    public static int RankSlot(Dictionary<int, int?> scores, int pid)
    {
        var score = scores[pid];
        if (score is null)
        {
            return 4;
        }

        return scores.Count(item => item.Key != pid && item.Value.HasValue && item.Value.Value > score.Value);
    }

    /// <summary>实际发放折算成的名次效用：以第 3/4 名为零点，与规则结算表同口径。</summary>
    public static double RealizedUtility(
        (double Gold, double Loss) grant, (int Gold, int Loss)[] rewards, double shadow) =>
        (grant.Gold - shadow * grant.Loss) - (rewards[2].Gold - shadow * rewards[2].Loss);

    public static string SpecLabel((string Strategy, double Courage) spec) => spec.Strategy switch
    {
        "model" => "模型",
        "mixture" => "混合",
        "blend" => $"固定混合(λ={spec.Courage})",
        "oracle" => "Oracle",
        _ => $"基线(c={spec.Courage})",
    };

    /// <summary>
    /// 按 (局, 轮, 玩家, 用途) 独立的随机流（共同随机数）。同一局号下不同策略组合共享同一套随机数：
    /// 某位玩家本轮第 k 次抽牌、商店第 j 次购买落在同一个随机数上，策略差异不再带动整条随机流错位。
    /// 种子经 splitmix64 强混合（不用线性哈希 + new Random(int)：相邻种子会给出一排相关的流，
    /// 而整排局号、玩家号的种子恰好落在等差数列上）。
    /// </summary>
    public static Random Stream(int seed, int roundIndex, int pid, string purpose)
    {
        unchecked
        {
            var hash = 0x243F6A8885A308D3UL;
            hash = Mix(hash ^ (ulong)(uint)seed);
            hash = Mix(hash ^ (((ulong)(uint)roundIndex << 32) | (uint)pid));
            foreach (var character in purpose)
            {
                hash = Mix(hash ^ character);
            }

            return new StreamRandom(hash);
        }
    }

    private static ulong Mix(ulong value)
    {
        unchecked
        {
            value += 0x9E3779B97F4A7C15UL;
            value = (value ^ (value >> 30)) * 0xBF58476D1CE4E5B9UL;
            value = (value ^ (value >> 27)) * 0x94D049BB133111EBUL;
            return value ^ (value >> 31);
        }
    }

    /// <summary>splitmix64 随机流：64 位种子强混合后逐步生成，不受 new Random(int) 32 位种子空间的限制。</summary>
    private sealed class StreamRandom : Random
    {
        private ulong state;

        public StreamRandom(ulong seed) => state = seed;

        private ulong NextUInt64()
        {
            unchecked
            {
                state += 0x9E3779B97F4A7C15UL;
                var z = state;
                z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9UL;
                z = (z ^ (z >> 27)) * 0x94D049BB133111EBUL;
                return z ^ (z >> 31);
            }
        }

        private int NextBelow(int bound) =>
            bound <= 1 ? 0 : (int)(((UInt128)NextUInt64() * (ulong)(uint)bound) >> 64);

        public override int Next() => (int)(NextUInt64() >> 33);

        public override int Next(int maxValue)
        {
            if (maxValue < 0)
            {
                throw new ArgumentOutOfRangeException(nameof(maxValue));
            }

            return NextBelow(maxValue);
        }

        public override int Next(int minValue, int maxValue)
        {
            if (minValue > maxValue)
            {
                throw new ArgumentOutOfRangeException(nameof(minValue));
            }

            return minValue + NextBelow(maxValue - minValue);
        }

        public override double NextDouble() => (NextUInt64() >> 11) * (1.0 / (1UL << 53));

        protected override double Sample() => NextDouble();
    }

    private static int WeightedCount(Random rng, double[] weights)
    {
        var total = weights.Sum();
        var roll = rng.NextDouble() * total;
        for (var index = 0; index < weights.Length; index++)
        {
            roll -= weights[index];
            if (roll <= 0)
            {
                return index;
            }
        }

        return weights.Length - 1;
    }

    private static Distribution ActualDistribution(
        PlayerState state,
        PlayerState[] view,
        KnownEffectsModel model,
        Solution solution,
        List<Player> players,
        Dictionary<int, Tree> baselineTrees,
        Distribution[]? others = null)
    {
        if (state.Status == Status.Bust)
        {
            return new Distribution { Bust = 1.0 };
        }

        if (state.Status == Status.Stand)
        {
            var stood = new Distribution();
            stood.Add(Solver.Slot(OpponentModel.StandingScore(state, model)), 1.0);
            return stood;
        }

        var player = players.First(item => item.Pid == state.Pid);
        if (player.Strategy == "baseline")
        {
            var tree = baselineTrees[state.Pid];
            return Solver.FinalDistribution(state, tree, Baseline.BuildPolicy(state, tree, view, player.Courage));
        }

        // 模型类对手按均衡最优响应；条件重解时 others 已含我被钉死的分布
        var opponentOthers = others ?? view.Where(other => other.Pid != state.Pid)
            .Select(other => solution.Distributions[other.Pid]).ToArray();
        var (_, draw) = Solver.BestResponse(state, solution.Trees[state.Pid], opponentOthers);
        return Solver.FinalDistribution(state, solution.Trees[state.Pid], new Policy(draw));
    }

    private static OpponentBelief BeliefOf(Player player, int pid)
    {
        if (!player.Beliefs.TryGetValue(pid, out var belief))
        {
            player.Beliefs[pid] = belief = new OpponentBelief();
        }

        return belief;
    }

    private static (string Action, double? Predicted) Decide(
        Player player,
        PlayerState[] view,
        KnownEffectsModel model,
        Solution? solution,
        List<Player> players,
        Dictionary<int, Tree> baselineTrees)
    {
        var me = next_state(view, player.Pid);
        if (player.Strategy == "baseline")
        {
            var tree = baselineTrees[player.Pid];
            var policy = Baseline.BuildPolicy(me, tree, view, player.Courage);
            return (policy.DrawProb(tree.RootIndex) > 0.5 ? "draw" : "stand", null);
        }

        solution ??= Solver.Solve(view, model);
        if (player.Strategy is "mixture" or "blend")
        {
            var fixedBelief = player.Strategy == "blend"
                ? OpponentModel.FixedBelief(player.Courage, BlendCourage)
                : null;
            var decision = Solver.RecommendFromSolution(
                view,
                player.Pid,
                solution,
                null,
                (state, postView, others, solved, scratch) => OpponentModel.MixtureDistribution(
                    state, postView, model, solved, baselineTrees,
                    fixedBelief ?? BeliefOf(player, state.Pid), others, scratch));
            return (decision.Action, decision.Value);
        }

        if (player.Strategy == "oracle")
        {
            var decision = Solver.RecommendFromSolution(
                view,
                player.Pid,
                solution,
                null,
                (state, postView, others, solved, _) => ActualDistribution(
                    state, postView, model, solved, players, baselineTrees, others));
            return (decision.Action, decision.Value);
        }

        var modelDecision = Solver.RecommendFromSolution(view, player.Pid, solution);
        return (modelDecision.Action, modelDecision.Value);
    }

    private static PlayerState next_state(PlayerState[] view, int pid) =>
        view.First(state => state.Pid == pid);

    public static Dictionary<int, double> PlayRound(
        int seed,
        List<Player> players,
        List<double?>? predictionSink = null,
        List<RoundStats>? statsSink = null,
        int roundIndex = 1,
        Dictionary<int, int?>? scoresSink = null)
    {
        RoundObserver?.Invoke(players);
        var rewards = RoundRewards(roundIndex);
        var shadows = players.ToDictionary(player => player.Pid, player => RadishShadow(player, rewards));
        var states = new Dictionary<int, PlayerState>();
        foreach (var player in players)
        {
            var rng = Stream(seed, roundIndex, player.Pid, "ops");
            var others = players.Where(other => other.Pid != player.Pid).Select(other => other.Deck).ToArray();
            foreach (var effect in player.Effects)
            {
                Blessings.ApplyOps(effect.RoundStartOps, rng, player.Deck, Array.Empty<Card>(), others);
                Blessings.ApplyOps(effect.DrawOps, rng, player.Deck);
            }

            var (limit, extra) = Blessings.RoundStartModifiers(player.Effects.ToArray(), player.Deck);
            states[player.Pid] = new PlayerState(
                player.Pid,
                Array.Empty<Card>(),
                player.Deck.Count,
                Array.Empty<Card>(),
                0,
                limit + player.BonusLimit,
                extra + player.BonusExtra,
                Status.Active,
                0);
        }

        var drawRng = players.ToDictionary(
            player => player.Pid, player => Stream(seed, roundIndex, player.Pid, "draw"));

        var model = new KnownEffectsModel(
            players.ToDictionary(player => player.Pid, player => player.Effects.ToArray()),
            players.ToDictionary(player => player.Pid, player => player.Deck.ToArray()));

        var firstTurn = true;
        var warm = new Dictionary<int, Distribution>();
        var drawnCards = players.ToDictionary(player => player.Pid, _ => new List<Card>());
        var drawCounts = players.ToDictionary(player => player.Pid, _ => 0);
        while (true)
        {
            var active = players.Where(player => states[player.Pid].Status == Status.Active).ToList();
            if (active.Count == 0)
            {
                break;
            }

            var view = players.Select(player => states[player.Pid] with { KnownDeck = player.Deck.ToArray() }).ToArray();
            Solution? solution = null;
            if (active.Any(player => player.Strategy is "model" or "mixture" or "blend" or "oracle"))
            {
                solution = Solver.Solve(
                    view, model, SolveIterations,
                    initial: warm.Count > 0 ? warm : null);
                warm = solution.Distributions;
            }

            var needsAllTrees = active.Any(player => player.Strategy is "mixture" or "blend" or "oracle");
            var baselineTrees = active
                .Where(player => needsAllTrees || player.Strategy == "baseline")
                .ToDictionary(
                    player => player.Pid,
                    player => TreeBuilder.Build(
                        states[player.Pid],
                        new VisibleOnlyModel(),
                        view,
                        states[player.Pid].DeckCount <= Solver.ExactDeckSize));

            var actions = new Dictionary<int, string>();
            foreach (var player in active)
            {
                var (action, predicted) = Decide(
                    player, view, model, solution, players, baselineTrees);
                actions[player.Pid] = action;
                if (predictionSink is not null && firstTurn && player.Pid == 0)
                {
                    predictionSink.Add(predicted);
                }
            }

            foreach (var player in active)
            {
                if (player.Strategy == "mixture")
                {
                    OpponentModel.Observe(
                        player.Beliefs, view, solution!, baselineTrees, actions, player.Pid);
                }
            }

            firstTurn = false;
            foreach (var player in active)
            {
                var state = states[player.Pid];
                if (actions[player.Pid] == "stand" || player.Deck.Count == 0 ||
                    drawCounts[player.Pid] >= MaxDrawsPerRound)
                {
                    states[player.Pid] = state with { Status = Status.Stand };
                    continue;
                }

                var pid = player.Pid;
                var effects = model.EffectsOf(pid);
                var rng = drawRng[pid];
                var table = model.TableOf(pid);
                var node = Blessings.RootNode(state, effects);
                Card card;
                if (effects.Any(effect => effect.DrawPickOf3) && player.Deck.Count >= 12)
                {
                    card = RevealAndChoose(player, state, effects, table, rng);
                }
                else
                {
                    card = player.Deck[rng.Next(player.Deck.Count)];
                    player.Deck.Remove(card);
                }

                var outcome = Blessings.ApplyDraw(node, card, table, effects, state);
                if (outcome.Elegy && player.Deck.Count > 0)
                {
                    // 7的挽歌：牌库中随机 1 张牌的点数变为 7
                    var target = rng.Next(player.Deck.Count);
                    player.Deck[target] = Blessings.To7(player.Deck[target]);
                }

                if (Blessings.HasRule(effects, "add_temp"))
                {
                    // 一即为三：向牌库洗入 1 张点数为 3、带随机附术的临时牌
                    player.Deck.Add(new Card(2, -1, rng.Next(4)));
                }

                var cardAfter = outcome.After ?? card;
                drawnCards[pid].Add(cardAfter);
                drawCounts[pid]++;
                Card[] newHand;
                if (outcome.Discarded)
                {
                    newHand = state.Hand; // 回溯：丢弃这张牌，不进手牌
                }
                else
                {
                    newHand = state.Hand.Append(cardAfter).ToArray();
                    var handLimit = Blessings.HandLimitOf(effects);
                    if (handLimit > 0 && newHand.Length > handLimit)
                    {
                        newHand = newHand[^handLimit..]; // 裁军：手牌上限恒为 3 张
                    }
                }

                states[pid] = new PlayerState(
                    pid,
                    Array.Empty<Card>(),
                    player.Deck.Count,
                    newHand,
                    outcome.Points,
                    outcome.Limit,
                    outcome.Extra,
                    outcome.Busted ? Status.Bust : Status.Active,
                    outcome.SoftAces,
                    outcome.GuardUsed,
                    outcome.LimitUsed,
                    outcome.LimitTriggers);
                if (Blessings.HasRule(effects, "all_limit"))
                {
                    // 忌惮：持有者抽牌时，所有仍活跃的玩家本轮点数上限 +2
                    foreach (var other in players)
                    {
                        if (other.Pid != pid && states[other.Pid].Status == Status.Active)
                        {
                            states[other.Pid] = states[other.Pid] with { Limit = states[other.Pid].Limit + 2 };
                        }
                    }
                }
            }
        }

        var scores = new Dictionary<int, int?>();
        foreach (var player in players)
        {
            var state = states[player.Pid];
            if (state.Status == Status.Bust)
            {
                scores[player.Pid] = null;
                continue;
            }

            var effects = model.EffectsOf(player.Pid);
            var visible = state with { KnownDeck = player.Deck.ToArray() };
            scores[player.Pid] = Blessings.SettleScore(Blessings.RootNode(visible, effects), visible, effects);
        }

        if (scoresSink is not null)
        {
            foreach (var (pid, score) in scores)
            {
                scoresSink[pid] = score;
            }
        }

        var best = scores.Values.Where(score => score.HasValue).Select(score => score!.Value).DefaultIfEmpty(int.MinValue).Max();
        var winners = scores.Where(item => item.Value.HasValue && item.Value.Value == best).Select(item => item.Key).ToList();
        var share = winners.Count == 0 ? 0.0 : 1.0 / winners.Count;
        var grants = SettleRewards(scores, rewards);
        statsSink?.Add(new RoundStats(
            states[0].Status == Status.Bust,
            scores[0],
            drawCounts[0],
            RealizedUtility(grants[0], rewards, shadows[0])));

        foreach (var player in players)
        {
            var (gold, loss) = grants[player.Pid];
            player.Gold += gold;
            player.Radish = Math.Max(0.0, player.Radish - loss);
            var hand = states[player.Pid].Hand;
            // 本轮抽到的所有牌（含 回溯 弃掉的、裁军 丢弃的）都回收进牌库
            player.Deck.AddRange(drawnCards[player.Pid]);
            var rng = Stream(seed, roundIndex, player.Pid, "settle");
            var effects = model.EffectsOf(player.Pid);
            foreach (var effect in effects)
            {
                Blessings.ApplyOps(effect.SettleOps, rng, player.Deck, hand);
            }
        }

        return players.ToDictionary(player => player.Pid, player => winners.Contains(player.Pid) ? share : 0.0);
    }

    /// <summary>
    /// 入伍检查：查看牌库 3 张牌，选"抽到后结算分"最高的一张（并列取牌面序最小者）；
    /// 与建树时的静态准则一致（TreeBuilder.ChooseOfThree）。
    /// </summary>
    private static Card RevealAndChoose(
        Player player, PlayerState state, Blessing[] effects, int[]? table, Random rng)
    {
        var n = player.Deck.Count;
        var pool = Enumerable.Range(0, n).ToArray();
        var chosen = new int[3];
        for (var k = 0; k < 3; k++)
        {
            var j = k + rng.Next(n - k);
            (pool[k], pool[j]) = (pool[j], pool[k]);
            chosen[k] = pool[k];
        }

        var bestIndex = -1;
        var bestPriority = double.NegativeInfinity;
        long bestKey = 0;
        foreach (var index in chosen)
        {
            var card = player.Deck[index];
            var outcome = Blessings.ApplyDraw(Blessings.RootNode(state, effects), card, table, effects, state);
            double priority;
            if (outcome.Busted)
            {
                priority = -1000.0;
            }
            else
            {
                var remaining = player.Deck.Where((_, i) => i != index).ToArray();
                var afterState = state with
                {
                    KnownDeck = remaining,
                    Hand = state.Hand.Append(outcome.After ?? card).ToArray(),
                    Points = outcome.Points,
                    SoftAces = outcome.SoftAces,
                    Limit = outcome.Limit,
                    Extra = outcome.Extra,
                    GuardUsed = outcome.GuardUsed,
                    LimitUsed = outcome.LimitUsed,
                    LimitTriggers = outcome.LimitTriggers,
                };
                priority = Blessings.SettleScore(Blessings.RootNode(afterState, effects), afterState, effects);
            }

            var key = Blessings.CardKey(card);
            if (bestIndex < 0 || priority > bestPriority || (priority == bestPriority && key < bestKey))
            {
                bestIndex = index;
                bestPriority = priority;
                bestKey = key;
            }
        }

        var picked = player.Deck[bestIndex];
        player.Deck.RemoveAt(bestIndex);
        return picked;
    }

    private static void OpenPack(Random rng, List<Card> deck)
    {
        var kind = Packs[rng.Next(Packs.Length)];
        if (kind is "随机变化" or "花色变化" or "附术变化")
        {
            if (deck.Count == 0)
            {
                return;
            }

            var sample = Enumerable.Range(0, deck.Count).OrderBy(_ => rng.Next()).Take(Math.Min(7, deck.Count)).ToArray();
            var index = sample[rng.Next(sample.Length)];
            string change;
            if (kind == "随机变化")
            {
                var options = ChangePool.OrderBy(_ => rng.Next()).Take(4).ToArray();
                change = options[rng.Next(options.Length)];
            }
            else if (kind == "花色变化")
            {
                change = $"变{Card.SuitCodes[rng.Next(4)]}";
            }
            else
            {
                change = $"附术·{Card.EnchantNames[rng.Next(4)]}";
            }

            var card = deck[index];
            switch (change)
            {
                case "删除":
                    if (deck.Count > 6)
                    {
                        deck.RemoveAt(index);
                    }

                    break;
                case "变7":
                    deck[index] = card with { Rank = 6 };
                    break;
                case "变A":
                    deck[index] = card with { Rank = 0 };
                    break;
                default:
                    if (change.StartsWith("附术·"))
                    {
                        deck[index] = card with { Enchant = Array.IndexOf(Card.EnchantNames, change[3..]) };
                    }
                    else
                    {
                        deck[index] = card with { Suit = Array.IndexOf(Card.SuitCodes, change[1..]) };
                    }

                    break;
            }

            return;
        }

        Card[] options2;
        if (PackSuits.TryGetValue(kind, out var suit))
        {
            options2 = Enumerable.Range(0, 3).Select(_ => new Card(rng.Next(13), suit)).ToArray();
        }
        else if (kind == "小牌牌包")
        {
            options2 = Enumerable.Range(0, 3).Select(_ => new Card(1 + rng.Next(5), rng.Next(4))).ToArray();
        }
        else if (kind == "大牌牌包")
        {
            options2 = Enumerable.Range(0, 3).Select(_ => new Card(6 + rng.Next(4), rng.Next(4))).ToArray();
        }
        else if (kind == "肖像牌牌包")
        {
            options2 = Enumerable.Range(0, 3).Select(_ => new Card(10 + rng.Next(3), rng.Next(4))).ToArray();
        }
        else
        {
            options2 = Enumerable.Range(0, 3).Select(_ => new Card(rng.Next(13), rng.Next(4), rng.Next(4))).ToArray();
        }

        deck.Add(options2[rng.Next(options2.Length)]);
    }

    /// <summary>模拟玩家在获得祝福时选一次花色：默认取牌库里最多的花色，RandomSuitChoice 时随机。</summary>
    public static bool RandomSuitChoice { get; set; }

    private static Blessing ChooseSuitOnce(Blessing effect, IReadOnlyList<Card> deck, Random rng)
    {
        if (!effect.NeedsSuitChoice || effect.Suits.Length > 0)
        {
            return effect;
        }

        var suit = RandomSuitChoice ? rng.Next(4) : Blessings.ChosenSuit(effect, deck);
        return Blessings.WithChosenSuit(effect, suit);
    }

    private static void ShopVisit(int seed, int roundIndex, Player player, int rankSlot)
    {
        var regularFull = player.Effects.Count(effect => !effect.Additional) >= Blessings.MaxRegular;
        var gateRng = Stream(seed, roundIndex, player.Pid, "shop-gate");
        var blessingRng = Stream(seed, roundIndex, player.Pid, "shop-blessing");
        var deckRng = Stream(seed, roundIndex, player.Pid, "shop-deck");
        var purchases = 0;
        var packs = 0;
        if (gateRng.NextDouble() < ResourceGate[rankSlot])
        {
            if (blessingRng.NextDouble() < (regularFull ? BlessingGateFull : BlessingGateOpen)[rankSlot])
            {
                purchases = WeightedCount(blessingRng, BlessingCount);
            }

            if (deckRng.NextDouble() < DeckChangeGate[rankSlot])
            {
                packs = WeightedCount(deckRng, DeckChangeCount);
            }
        }

        for (var index = 0; index < purchases; index++)
        {
            var rng = Stream(seed, roundIndex, player.Pid, $"blessing:{index}");
            var regular = player.Effects.Count(effect => !effect.Additional);
            var effect = Blessings.DrawBlessing(rng, player.Effects.ToArray(), regular >= Blessings.MaxRegular);
            if (effect is null)
            {
                break;
            }

            player.Effects.Add(ChooseSuitOnce(effect, player.Deck, rng));
            Blessings.ApplyOps(effect.AcquireOps, rng, player.Deck);
        }

        var shopRng = Stream(seed, roundIndex, player.Pid, "shop-ops");
        foreach (var effect in player.Effects)
        {
            Blessings.ApplyOps(effect.ShopOps, shopRng, player.Deck);
            // 变彩：进入商店时重复"变一张 + 上限 +1"
            player.BonusLimit += effect.ShopLimit;
        }

        var before = player.Deck.Count;
        for (var index = 0; index < packs; index++)
        {
            OpenPack(Stream(seed, roundIndex, player.Pid, $"pack:{index}"), player.Deck);
        }

        var rollRng = Stream(seed, roundIndex, player.Pid, "shop-rolls");
        var gained = player.Deck.Skip(before).ToArray();
        foreach (var card in gained)
        {
            foreach (var effect in player.Effects)
            {
                if (effect.DuplicateGained)
                {
                    player.Deck.Add(card);
                }

                if (effect.GainLimitChance > 0 && rollRng.NextDouble() < effect.GainLimitChance)
                {
                    player.BonusLimit++;
                }

                if (effect.GainSuitLimit && effect.Suits.Length > 0
                    && Blessings.InSuit(card, effect.Suits[0]))
                {
                    player.BonusLimit++;
                }
            }
        }

        for (var index = 0; index < purchases; index++)
        {
            foreach (var effect in player.Effects)
            {
                if (effect.PurchaseExtraChance > 0 && rollRng.NextDouble() < effect.PurchaseExtraChance)
                {
                    player.BonusExtra++;
                }
            }
        }
    }

    public static List<double> SimulateGame(
        int seed,
        IReadOnlyList<(string Strategy, double Courage)> specs,
        int rounds = 5,
        List<double?>? predictions = null,
        List<RoundStats>? stats = null,
        List<double>? utilities = null)
    {
        var rng = Stream(seed, 0, 0, "init");
        var deck = new List<Card>();
        foreach (var rank in Card.RankNames.Select((_, index) => index))
        {
            for (var suit = 0; suit < 4; suit++)
            {
                deck.Add(new Card(rank, suit));
            }
        }

        for (var index = deck.Count - 1; index > 0; index--)
        {
            var swap = rng.Next(index + 1);
            (deck[index], deck[swap]) = (deck[swap], deck[index]);
        }

        var players = new List<Player>();
        for (var pid = 0; pid < specs.Count; pid++)
        {
            var cards = deck.Skip(pid * 10).Take(10).ToList();
            for (var index = 0; index < cards.Count; index++)
            {
                if (rng.NextDouble() < 0.1)
                {
                    cards[index] = cards[index] with { Enchant = rng.Next(4) };
                }
            }

            var player = new Player { Pid = pid, Strategy = specs[pid].Strategy, Courage = specs[pid].Courage };
            player.Deck.AddRange(cards);
            players.Add(player);
        }

        var results = new List<double>();
        for (var round = 0; round < rounds; round++)
        {
            List<double?>? sink = predictions is null ? null : new List<double?>();
            var roundStats = stats is null && utilities is null ? null : new List<RoundStats>();
            var scores = new Dictionary<int, int?>();
            var shares = PlayRound(seed, players, sink, roundStats, round + 1, scores);
            results.Add(shares[0]);
            predictions?.Add(sink is { Count: > 0 } ? sink[0] : null);
            stats?.Add(roundStats![0]);
            utilities?.Add(roundStats![0].Utility);
            foreach (var player in players)
            {
                ShopVisit(seed, round + 1, player, RankSlot(scores, player.Pid));
            }
        }

        return results;
    }
}
