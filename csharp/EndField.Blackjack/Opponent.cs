using System.Globalization;

namespace EndField.Blackjack;

/// <summary>单个对手的候选模型后验（均衡 + 显示概率基线族）。</summary>
public sealed class OpponentBelief
{
    public Dictionary<string, double> Weights { get; } = OpponentModel.CandidateKeys()
        .ToDictionary(key => key, _ => 1.0 / OpponentModel.CandidateKeys().Length);

    public void Update(IReadOnlyDictionary<string, double> likelihoods)
    {
        var total = 0.0;
        foreach (var key in Weights.Keys.ToArray())
        {
            Weights[key] *= likelihoods[key];
            total += Weights[key];
        }

        foreach (var key in Weights.Keys.ToArray())
        {
            Weights[key] /= total;
        }
    }
}

/// <summary>
/// 对手模型混合与在线识别：自洽均衡 ↔ 显示概率基线族。
/// 真实对手多半是看游戏显示的爆牌概率、按某个勇气值行动的人，而不是互为最优响应的均衡玩家；
/// 这里给每位对手维护候选模型的后验，按其每回合实际动作做贝叶斯更新。
/// </summary>
public static class OpponentModel
{
    public const double LikelihoodNoise = 0.1;
    public const double MinWeight = 0.02;
    public const string Equilibrium = "equilibrium";

    public static readonly double[] CandidateCourages = { 0.2, 0.4, 0.6 };

    public static string[] CandidateKeys() =>
        new[] { Equilibrium }
            .Concat(CandidateCourages.Select(
                courage => $"baseline:{courage.ToString(CultureInfo.InvariantCulture)}"))
            .ToArray();

    /// <summary>固定权重的对手模型：均衡占 equilibriumWeight，其余给指定勇气值的基线（不做在线更新）。</summary>
    public static OpponentBelief FixedBelief(double equilibriumWeight, double baselineCourage)
    {
        var belief = new OpponentBelief();
        foreach (var key in belief.Weights.Keys.ToArray())
        {
            belief.Weights[key] = 0.0;
        }

        belief.Weights[Equilibrium] = equilibriumWeight;
        belief.Weights[$"baseline:{baselineCourage.ToString(CultureInfo.InvariantCulture)}"] =
            1.0 - equilibriumWeight;
        return belief;
    }

    /// <summary>候选模型在该对手当前状态下的策略与对应的树。</summary>
    public static (Policy Policy, Tree Tree) Candidate(
        PlayerState state,
        PlayerState[] view,
        Solution solution,
        Dictionary<int, Tree> baselineTrees,
        string key)
    {
        if (key == Equilibrium)
        {
            return (solution.Policies[state.Pid], solution.Trees[state.Pid]);
        }

        var tree = baselineTrees[state.Pid];
        var courage = double.Parse(key.Split(':')[1], CultureInfo.InvariantCulture);
        return (Baseline.BuildPolicy(state, tree, view, courage), tree);
    }

    /// <summary>
    /// 按后验加权的对手最终结算分分布。others 给出时均衡分量改用条件重解的最优响应；
    /// scratch 用来缓存基线分量（它们只依赖视图，不随迭代变化）。
    /// </summary>
    public static Distribution MixtureDistribution(
        PlayerState state,
        PlayerState[] view,
        KnownEffectsModel model,
        Solution solution,
        Dictionary<int, Tree> baselineTrees,
        OpponentBelief belief,
        Distribution[]? others = null,
        Dictionary<string, Distribution>? scratch = null)
    {
        if (state.Status == Status.Bust)
        {
            return new Distribution { Bust = 1.0 };
        }

        if (state.Status == Status.Stand)
        {
            var stood = new Distribution();
            stood.Add(Solver.Slot(StandingScore(state, model)), 1.0);
            return stood;
        }

        Distribution? result = null;
        var total = 0.0;
        foreach (var (key, weight) in belief.Weights)
        {
            if (weight < MinWeight)
            {
                continue;
            }

            Distribution distribution;
            if (key == Equilibrium)
            {
                distribution = others is null
                    ? solution.Distributions[state.Pid]
                    : Solver.FinalDistribution(
                        state,
                        solution.Trees[state.Pid],
                        new Policy(Solver.BestResponse(state, solution.Trees[state.Pid], others).DrawProb));
            }
            else
            {
                var cacheKey = $"{state.Pid}:{key}";
                if (scratch is null || !scratch.TryGetValue(cacheKey, out var cached))
                {
                    var (policy, tree) = Candidate(state, view, solution, baselineTrees, key);
                    cached = Solver.FinalDistribution(state, tree, policy);
                    scratch?.Add(cacheKey, cached);
                }

                distribution = cached;
            }

            total += weight;
            result = result is null ? distribution : Solver.Mix(result, distribution, weight / total);
        }

        return result ?? new Distribution { Bust = 1.0 };
    }

    /// <summary>各候选模型对"该对手本回合抽牌/停牌"的似然；候选策略是确定性的，用平滑避免后验被打到 0。</summary>
    public static Dictionary<string, double> ActionLikelihoods(
        PlayerState state,
        PlayerState[] view,
        Solution solution,
        Dictionary<int, Tree> baselineTrees,
        bool drew)
    {
        var likelihoods = new Dictionary<string, double>();
        foreach (var key in CandidateKeys())
        {
            var (policy, tree) = Candidate(state, view, solution, baselineTrees, key);
            var drawProbability = policy.DrawProb(tree.RootIndex);
            var observed = drew ? drawProbability : 1.0 - drawProbability;
            likelihoods[key] = (1.0 - 2.0 * LikelihoodNoise) * observed + LikelihoodNoise;
        }

        return likelihoods;
    }

    /// <summary>按本回合观测到的对手动作更新后验（已停牌/爆牌的对手没有新信息）。</summary>
    public static void Observe(
        Dictionary<int, OpponentBelief> beliefs,
        PlayerState[] view,
        Solution solution,
        Dictionary<int, Tree> baselineTrees,
        Dictionary<int, string> actions,
        int observerPid)
    {
        foreach (var state in view)
        {
            if (state.Pid == observerPid || !actions.ContainsKey(state.Pid))
            {
                continue;
            }

            if (!beliefs.TryGetValue(state.Pid, out var belief))
            {
                beliefs[state.Pid] = belief = new OpponentBelief();
            }

            belief.Update(ActionLikelihoods(
                state, view, solution, baselineTrees, actions[state.Pid] == "draw"));
        }
    }

    internal static int StandingScore(PlayerState state, KnownEffectsModel model)
    {
        var effects = model.EffectsOf(state.Pid);
        return Blessings.SettleScore(Blessings.RootNode(state, effects), state, effects);
    }
}
