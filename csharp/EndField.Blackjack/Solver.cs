namespace EndField.Blackjack;

public sealed record Solution(
    Dictionary<int, Policy> Policies,
    Dictionary<int, Distribution> Distributions,
    Dictionary<int, Tree> Trees,
    int Iterations,
    bool Converged);

public sealed record Decision(string Action, double ValueIfStand, double ValueIfDraw, double Value, double DrawProb);

/// <summary>最终结算分分布：按分数索引的数组 + 爆牌概率，并记录最大的非零分数以免遍历空槽。</summary>
public sealed class Distribution
{
    public readonly double[] Values = new double[Solver.ScoreCap];

    public double Bust;

    public int MaxScore = -1;

    public int MinScore = Solver.ScoreCap;

    public void Add(int score, double value)
    {
        Values[score] += value;
        if (value != 0.0)
        {
            if (score > MaxScore)
            {
                MaxScore = score;
            }

            if (score < MinScore)
            {
                MinScore = score;
            }
        }
    }
}

/// <summary>按结算分惰性计算的名次效用曲线（树上大量节点共用同一批对手分布）。</summary>
public sealed class UtilityCurve
{
    private readonly Distribution[] _others;
    private readonly Utility _utility;
    private readonly double[] _values = new double[Solver.ScoreCap];
    private readonly bool[] _ready = new bool[Solver.ScoreCap];
    private readonly double[][] _above;
    private readonly double[] _aboveScratch;
    private readonly double[] _equalScratch;

    public UtilityCurve(Distribution[] others, Utility utility)
    {
        _others = others;
        _utility = utility;
        // 每位对手的 P(>score) 后缀和一次算好，Get 不再每次重扫分布
        _above = new double[others.Length][];
        for (var index = 0; index < others.Length; index++)
        {
            var distribution = others[index];
            var above = new double[Solver.ScoreCap + 1];
            var running = 0.0;
            for (var score = Solver.ScoreCap - 1; score >= 0; score--)
            {
                above[score] = running;
                if (score <= distribution.MaxScore)
                {
                    running += distribution.Values[score];
                }
            }

            _above[index] = above;
        }

        _aboveScratch = new double[others.Length];
        _equalScratch = new double[others.Length];
    }

    public double Bust => _utility.Bust;

    public double Get(int score)
    {
        if (!_ready[score])
        {
            _values[score] = Expected(score);
            _ready[score] = true;
        }

        return _values[score];
    }

    private double Expected(int score)
    {
        var length = _others.Length;
        if (length == 0)
        {
            return _utility.OfRank(1);
        }

        for (var index = 0; index < length; index++)
        {
            _aboveScratch[index] = _above[index][score];
            _equalScratch[index] = score <= _others[index].MaxScore ? _others[index].Values[score] : 0.0;
        }

        var total = 0.0;
        var combos = 1;
        for (var index = 0; index < length; index++)
        {
            combos *= 3;
        }

        for (var code = 0; code < combos; code++)
        {
            var probability = 1.0;
            var aboveCount = 0;
            var equalCount = 0;
            var rest = code;
            for (var index = 0; index < length; index++)
            {
                var kind = rest % 3;
                rest /= 3;
                if (kind == 0)
                {
                    probability *= _aboveScratch[index];
                    aboveCount++;
                }
                else if (kind == 1)
                {
                    probability *= _equalScratch[index];
                    equalCount++;
                }
                else
                {
                    probability *= 1.0 - _aboveScratch[index] - _equalScratch[index];
                }
            }

            total += probability * _utility.Tied(1 + aboveCount, 1 + equalCount);
        }

        return total;
    }
}

/// <summary>单轮求解：对手分布合成胜率曲线，自己的牌库上做精确反向归纳。</summary>
public static class Solver
{
    public const int ExactDeckSize = 20;

    // 2026-12-21: 默认边预算 30 万 → 200 万 → 100 万。200 万下 2000 局×8 轮单组合耗时过长
    // 且 Server GC 内存持续上涨（oracle/blend 对局 40 分钟+ / 16GB+），评测改用 100 万；
    // 实时决策仍由 DecisionServer.LiveMaxTreeEdges=2_000_000 覆盖 t19 精确树（117 万边）。
    public const int MaxTreeEdges = 1_000_000;

    public const int MaxSoftAces = 8;

    /// <summary>结算分上限；超过的分数夹到这个值（三位魔王 66 + 额外点数 + 结算加成约 120）。</summary>
    public const int ScoreCap = 128;

    public static int Slot(int score) => score < 0 ? 0 : Math.Min(score, ScoreCap - 1);

    public static Distribution FinalDistribution(PlayerState player, Tree tree, Policy policy)
    {
        if (player.Status == Status.Bust)
        {
            return new Distribution { Bust = 1.0 };
        }

        if (player.Status == Status.Stand)
        {
            var stood = new Distribution();
            stood.Add(Slot(tree.Score[tree.RootIndex]), 1.0);
            return stood;
        }

        var count = tree.Nodes.Count;
        var memo = new Distribution?[count];
        // 引用计数 + 对象池：节点分布用完（所有父边都累加过）就回收复用，避免每次调用分配节点数次 1KB 数组
        var refs = new int[count];
        foreach (var children in tree.ChildIndex)
        {
            for (var child = 0; child < children.Length; child++)
            {
                if (children[child] >= 0)
                {
                    refs[children[child]]++;
                }
            }
        }

        // 自底向上（按树的拓扑序：子先于父；显式循环，避免深树递归栈溢出）
        var pool = new Stack<Distribution>();
        foreach (var index in tree.BottomUpOrder)
        {
            var result = pool.Count > 0 ? pool.Pop() : new Distribution();
            var children = tree.ChildIndex[index];
            var drawProbability = children.Length > 0 ? policy.DrawProb(index) : 0.0;
            if (drawProbability < 1.0)
            {
                result.Add(Slot(tree.Score[index]), 1 - drawProbability);
            }

            if (drawProbability > 0.0)
            {
                var probabilities = tree.ChildProb[index];
                for (var child = 0; child < children.Length; child++)
                {
                    var weight = drawProbability * probabilities[child];
                    if (children[child] < 0)
                    {
                        result.Bust += weight;
                        continue;
                    }

                    var childIndex = children[child];
                    var sub = memo[childIndex]!;
                    if (weight != 0.0 && sub.MaxScore >= 0)
                    {
                        for (var score = sub.MinScore; score <= sub.MaxScore; score++)
                        {
                            result.Values[score] += weight * sub.Values[score];
                        }

                        if (sub.MaxScore > result.MaxScore)
                        {
                            result.MaxScore = sub.MaxScore;
                        }

                        if (sub.MinScore < result.MinScore)
                        {
                            result.MinScore = sub.MinScore;
                        }
                    }

                    result.Bust += weight * sub.Bust;
                    if (--refs[childIndex] == 0)
                    {
                        Release(sub, pool);
                    }
                }
            }

            memo[index] = result;
        }

        return memo[tree.RootIndex]!;
    }

    private static void Release(Distribution distribution, Stack<Distribution> pool)
    {
        if (distribution.MaxScore >= 0)
        {
            Array.Clear(distribution.Values, distribution.MinScore, distribution.MaxScore - distribution.MinScore + 1);
        }

        distribution.MaxScore = -1;
        distribution.MinScore = ScoreCap;
        distribution.Bust = 0.0;
        pool.Push(distribution);
    }

    /// <summary>
    /// 以 score 收手时的期望名次效用；并列时按所占名次区间取平均，爆牌的对手不占名次。
    /// </summary>
    public static double ExpectedUtility(int score, Distribution[] others, Utility utility)
    {
        if (others.Length == 0)
        {
            return utility.OfRank(1);
        }

        var above = new double[others.Length];
        var equal = new double[others.Length];
        for (var index = 0; index < others.Length; index++)
        {
            var distribution = others[index];
            for (var slot = score + 1; slot <= distribution.MaxScore; slot++)
            {
                above[index] += distribution.Values[slot];
            }

            if (score <= distribution.MaxScore)
            {
                equal[index] = distribution.Values[score];
            }
        }

        var total = 0.0;
        var combos = 1;
        for (var index = 0; index < others.Length; index++)
        {
            combos *= 3;
        }

        for (var code = 0; code < combos; code++)
        {
            var probability = 1.0;
            var aboveCount = 0;
            var equalCount = 0;
            var rest = code;
            for (var index = 0; index < others.Length; index++)
            {
                var kind = rest % 3;
                rest /= 3;
                if (kind == 0)
                {
                    probability *= above[index];
                    aboveCount++;
                }
                else if (kind == 1)
                {
                    probability *= equal[index];
                    equalCount++;
                }
                else
                {
                    probability *= 1.0 - above[index] - equal[index];
                }
            }

            total += probability * utility.Tied(1 + aboveCount, 1 + equalCount);
        }

        return total;
    }

    public static (double[] Value, double[] DrawProb) BestResponse(
        PlayerState player, Tree tree, Distribution[] others, Utility? utility = null)
    {
        var effective = utility ?? Utility.WinShare;
        var curve = new UtilityCurve(others, effective);
        var value = new double[tree.Nodes.Count];
        var draw = new double[tree.Nodes.Count];
        if (player.Status != Status.Active)
        {
            value[tree.RootIndex] = player.Status == Status.Bust
                ? effective.Bust
                : curve.Get(Slot(tree.Score[tree.RootIndex]));
            return (value, draw);
        }

        // 自底向上（按树的拓扑序：子先于父；显式循环，避免深树递归栈溢出）
        foreach (var index in tree.BottomUpOrder)
        {
            var standValue = curve.Get(Slot(tree.Score[index]));
            var children = tree.ChildIndex[index];
            if (children.Length == 0)
            {
                value[index] = standValue;
                draw[index] = 0.0;
                continue;
            }

            var probabilities = tree.ChildProb[index];
            var drawValue = 0.0;
            for (var child = 0; child < children.Length; child++)
            {
                drawValue += probabilities[child] *
                    (children[child] < 0 ? curve.Bust : value[children[child]]);
            }

            if (drawValue > standValue)
            {
                value[index] = drawValue;
                draw[index] = 1.0;
            }
            else
            {
                value[index] = standValue;
                draw[index] = 0.0;
            }
        }

        return (value, draw);
    }

    public static double PolicyValue(
        Tree tree, Policy policy, Distribution[] others, double? forceRootDraw = null, Utility? utility = null)
    {
        var curve = new UtilityCurve(others, utility ?? Utility.WinShare);
        var root = tree.RootIndex;
        var standValue = curve.Get(Slot(tree.Score[root]));
        var children = tree.ChildIndex[root];
        if (children.Length == 0)
        {
            return standValue;
        }

        // 自底向上求各非根节点的策略价值（按树的拓扑序：子先于父；显式循环，避免深树递归栈溢出）
        var memo = new double[tree.Nodes.Count];
        foreach (var index in tree.BottomUpOrder)
        {
            if (index == root)
            {
                continue;
            }

            var nodeStand = curve.Get(Slot(tree.Score[index]));
            var nodeChildren = tree.ChildIndex[index];
            if (nodeChildren.Length == 0)
            {
                memo[index] = nodeStand;
                continue;
            }

            var nodeProbabilities = tree.ChildProb[index];
            var nodeDraw = 0.0;
            for (var child = 0; child < nodeChildren.Length; child++)
            {
                nodeDraw += nodeProbabilities[child] *
                    (nodeChildren[child] < 0 ? curve.Bust : memo[nodeChildren[child]]);
            }

            var nodeDrawProbability = policy.DrawProb(index);
            memo[index] = nodeDrawProbability * nodeDraw + (1 - nodeDrawProbability) * nodeStand;
        }

        var probabilities = tree.ChildProb[root];
        var drawValue = 0.0;
        for (var child = 0; child < children.Length; child++)
        {
            drawValue += probabilities[child] *
                (children[child] < 0 ? curve.Bust : memo[children[child]]);
        }

        var drawProbability = forceRootDraw ?? policy.DrawProb(root);
        return drawProbability * drawValue + (1 - drawProbability) * standValue;
    }

    public static Policy ThresholdPolicy(PlayerState player, Tree tree)
    {
        var threshold = player.Limit - 4;
        return Policy.FromNodes(tree, node => player.Status == Status.Active && node.Points < threshold ? 1.0 : 0.0);
    }

    public static Distribution Mix(Distribution left, Distribution right, double weight)
    {
        var result = new Distribution();
        var limit = Math.Max(left.MaxScore, right.MaxScore);
        for (var score = 0; score <= limit; score++)
        {
            result.Values[score] = (1 - weight) * left.Values[score] + weight * right.Values[score];
        }

        result.MaxScore = limit;
        result.MinScore = Math.Min(left.MinScore, right.MinScore);
        result.Bust = (1 - weight) * left.Bust + weight * right.Bust;
        return result;
    }

    public static double Distance(Distribution left, Distribution right)
    {
        var distance = Math.Abs(left.Bust - right.Bust);
        var limit = Math.Max(left.MaxScore, right.MaxScore);
        for (var score = 0; score <= limit; score++)
        {
            distance = Math.Max(distance, Math.Abs(left.Values[score] - right.Values[score]));
        }

        return distance;
    }

    public static Distribution Average(IReadOnlyList<Distribution> distributions)
    {
        var result = new Distribution();
        var limit = distributions.Max(distribution => distribution.MaxScore);
        foreach (var distribution in distributions)
        {
            for (var score = 0; score <= limit; score++)
            {
                result.Values[score] += distribution.Values[score] / distributions.Count;
            }

            result.Bust += distribution.Bust / distributions.Count;
        }

        result.MaxScore = limit;
        result.MinScore = distributions.Min(distribution => distribution.MinScore);
        return result;
    }

    /// <summary>对"每个玩家最终结算分分布"做阻尼不动点迭代，再给出各自的最优响应。</summary>
    public static Solution Solve(
        PlayerState[] view,
        IEffectModel model,
        int iterations = 60,
        double damping = 0.6,
        double tolerance = 1e-6,
        Dictionary<int, Distribution>? initial = null,
        Dictionary<int, Utility>? utilities = null,
        int patience = 2,
        int maxTreeEdges = MaxTreeEdges)
    {
        var effective = view.ToDictionary(
            player => player.Pid,
            player => utilities is not null && utilities.TryGetValue(player.Pid, out var value)
                ? value
                : Utility.WinShare);
        var solved = new Dictionary<int, Tree>();
        foreach (var player in view)
        {
            if (player.Status == Status.Bust)
            {
                continue;
            }

            solved[player.Pid] = TreeBuilder.Build(
                player, model, view, player.DeckCount <= ExactDeckSize, maxTreeEdges);
        }

        var distributions = new Dictionary<int, Distribution>();
        foreach (var player in view)
        {
            if (initial is not null && initial.TryGetValue(player.Pid, out var warm))
            {
                distributions[player.Pid] = warm;
            }
            else if (player.Status == Status.Bust)
            {
                distributions[player.Pid] = new Distribution { Bust = 1.0 };
            }
            else
            {
                var tree = solved[player.Pid];
                distributions[player.Pid] = FinalDistribution(
                    player, tree, ThresholdPolicy(player, tree));
            }
        }

        var history = new List<Dictionary<int, Distribution>> { distributions };
        var converged = false;
        var early = false;
        var iteration = 0;
        var previous = new Dictionary<int, double>();
        var stable = 0;
        for (iteration = 1; iteration <= iterations; iteration++)
        {
            var updated = new Dictionary<int, Distribution>();
            var actions = new Dictionary<int, double>();
            foreach (var player in view)
            {
                if (player.Status == Status.Bust)
                {
                    updated[player.Pid] = distributions[player.Pid];
                    continue;
                }

                var others = view.Where(other => other.Pid != player.Pid)
                    .Select(other => distributions[other.Pid]).ToArray();
                var tree = solved[player.Pid];
                var (_, draw) = BestResponse(player, tree, others, effective[player.Pid]);
                actions[player.Pid] = draw[tree.RootIndex];
                var induced = FinalDistribution(player, tree, new Policy(draw));
                updated[player.Pid] = Mix(distributions[player.Pid], induced, damping);
            }

            var delta = view.Max(player => Distance(distributions[player.Pid], updated[player.Pid]));
            distributions = updated;
            history.Add(distributions);
            if (delta < tolerance)
            {
                converged = true;
                break;
            }

            if (SameActions(actions, previous))
            {
                stable++;
                if (stable >= patience)
                {
                    early = true;
                    break;
                }
            }
            else
            {
                stable = 0;
            }

            previous = actions;
        }

        if (!converged && !early)
        {
            var tail = history.Skip(history.Count / 2).ToList();
            distributions = view.ToDictionary(
                player => player.Pid,
                player => Average(tail.Select(step => step[player.Pid]).ToList()));
        }

        var policies = new Dictionary<int, Policy>();
        foreach (var player in view)
        {
            if (player.Status == Status.Bust)
            {
                policies[player.Pid] = new Policy(Array.Empty<double>());
                continue;
            }

            policies[player.Pid] = new Policy(BestResponse(
                player,
                solved[player.Pid],
                view.Where(other => other.Pid != player.Pid)
                    .Select(other => distributions[other.Pid]).ToArray(),
                effective[player.Pid]).DrawProb);
        }

        return new Solution(policies, distributions, solved, iteration, converged);
    }

    private static bool SameActions(Dictionary<int, double> left, Dictionary<int, double> right) =>
        left.Count == right.Count && left.All(item => right.TryGetValue(item.Key, out var value) && value == item.Value);

    /// <summary>
    /// 强制根节点动作后，对手针对这个动作重新求最优响应时，我的期望效用（条件重解）。
    /// 常规求解里"停"与"抽"共用同一组对手分布，等于假设对手不会因我的选择而改变打法；
    /// 这里把我的最终分布钉在"根动作强制为 forcedRoot、其余按最优响应"上，再让对手对它迭代。
    /// opponentModel 缺省时对手按均衡最优响应；混合臂与 Oracle 臂传入各自的口径，
    /// 并拿到"行动后的视图"（我停牌则状态变为已停牌，对手的 stands_ahead 会看到我）。
    /// scratch 是本次调用内的缓存，供对手模型缓存与我的分布无关的中间结果。
    /// </summary>
    public static double ConditionalValue(
        PlayerState[] view,
        int pid,
        Solution solution,
        double forcedRoot,
        Func<PlayerState, PlayerState[], Distribution[], Solution, Dictionary<string, Distribution>, Distribution>? opponentModel = null,
        Dictionary<int, Utility>? utilities = null,
        int iterations = 6,
        double damping = 0.6,
        double tolerance = 1e-6)
    {
        var me = view.First(player => player.Pid == pid);
        var tree = solution.Trees[pid];
        var utility = utilities is not null && utilities.TryGetValue(pid, out var value)
            ? value
            : Utility.WinShare;
        var postView = forcedRoot < 0.5
            ? view.Select(state => state.Pid == pid ? state with { Status = Status.Stand } : state).ToArray()
            : view;
        var scratch = new Dictionary<string, Distribution>();
        var distributions = new Dictionary<int, Distribution>(solution.Distributions);
        for (var iteration = 0; iteration < iterations; iteration++)
        {
            var myOthers = view.Where(player => player.Pid != pid)
                .Select(player => distributions[player.Pid]).ToArray();
            var (_, myDraw) = BestResponse(me, tree, myOthers, utility);
            myDraw[tree.RootIndex] = forcedRoot;
            var myDistribution = FinalDistribution(me, tree, new Policy(myDraw));
            var updated = new Dictionary<int, Distribution>();
            foreach (var player in view)
            {
                if (player.Pid == pid || player.Status == Status.Bust)
                {
                    updated[player.Pid] = distributions[player.Pid];
                    continue;
                }

                var others = view.Where(other => other.Pid != player.Pid)
                    .Select(other => other.Pid == pid ? myDistribution : distributions[other.Pid])
                    .ToArray();
                var induced = opponentModel is null
                    ? EquilibriumDistribution(player, solution, others, utilities)
                    : opponentModel(player, postView, others, solution, scratch);
                updated[player.Pid] = Mix(distributions[player.Pid], induced, damping);
            }

            var delta = view.Max(player => Distance(distributions[player.Pid], updated[player.Pid]));
            distributions = updated;
            if (delta < tolerance)
            {
                break;
            }
        }

        var finalOthers = view.Where(player => player.Pid != pid)
            .Select(player => distributions[player.Pid]).ToArray();
        var (_, finalDraw) = BestResponse(me, tree, finalOthers, utility);
        return PolicyValue(tree, new Policy(finalDraw), finalOthers, forcedRoot, utility);
    }

    private static Distribution EquilibriumDistribution(
        PlayerState player, Solution solution, Distribution[] others, Dictionary<int, Utility>? utilities)
    {
        var utility = utilities is not null && utilities.TryGetValue(player.Pid, out var item)
            ? item
            : Utility.WinShare;
        var (_, draw) = BestResponse(player, solution.Trees[player.Pid], others, utility);
        return FinalDistribution(player, solution.Trees[player.Pid], new Policy(draw));
    }

    public static Decision Recommend(
        PlayerState[] view,
        int pid,
        IEffectModel model,
        Dictionary<int, Utility>? utilities = null,
        int patience = 2,
        int maxTreeEdges = MaxTreeEdges)
    {
        var me = view.First(player => player.Pid == pid);
        if (me.Status != Status.Active)
        {
            throw new ArgumentException($"玩家 {pid} 已停牌或爆牌，无需决策");
        }

        var solution = Solve(view, model, utilities: utilities, patience: patience, maxTreeEdges: maxTreeEdges);
        return RecommendFromSolution(view, pid, solution, utilities);
    }

    /// <summary>在已算好的均衡解上做条件重解，给出"停/抽"各自的值。</summary>
    public static Decision RecommendFromSolution(
        PlayerState[] view,
        int pid,
        Solution solution,
        Dictionary<int, Utility>? utilities = null,
        Func<PlayerState, PlayerState[], Distribution[], Solution, Dictionary<string, Distribution>, Distribution>? opponentModel = null)
    {
        var tree = solution.Trees[pid];
        var standValue = ConditionalValue(view, pid, solution, 0.0, opponentModel, utilities);
        var drawValue = ConditionalValue(view, pid, solution, 1.0, opponentModel, utilities);
        var action = drawValue > standValue ? "draw" : "stand";
        return new Decision(
            action,
            standValue,
            drawValue,
            Math.Max(standValue, drawValue),
            solution.Policies[pid].DrawProb(tree.RootIndex));
    }
}
