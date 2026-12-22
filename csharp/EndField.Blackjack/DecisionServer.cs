using System.Diagnostics;
using System.Globalization;
using System.Text.Json;

namespace EndField.Blackjack;

/// <summary>
/// 面向自动测试框架的 JSON 决策接口。
///
/// 运行方式：
///   EndField.Blackjack.exe decide request.json
///   type request.json | EndField.Blackjack.exe decide
///   EndField.Blackjack.exe serve          # stdin/stdout 每行一个 JSON 请求
///
/// 协议与工作区 PlayerState / EffectModel 一一对应，不修改求解器的默认行为。
/// 支持 equilibrium（默认）、mixture（使用给定后验）、blend（固定权重）和 baseline（对照臂）。
/// </summary>
internal static class DecisionServer
{
    // 实时决策只有单局一次求解，20 秒窗口内远不需要离线评测那样卡 30 万边；
    // 一旦超预算 Build 会静默退回有放回近似（冻结上限/额外点数/临时牌累积）。
    // 实机 124337 round6 t19（一即为三+双生子+命结，精确树约 117 万边）因此被
    // 近似压成 停=抽=0.00026 平局选停牌，而精确树是 抽 0.992 / 停 0.0023。
    public const int LiveMaxTreeEdges = 2_000_000;

    private static readonly JsonSerializerOptions Options = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        PropertyNameCaseInsensitive = true,
        ReadCommentHandling = JsonCommentHandling.Skip,
        AllowTrailingCommas = true,
        WriteIndented = false,
    };

    private sealed class RequestDto
    {
        public string? RequestId { get; set; }
        public string Op { get; set; } = "decide";
        public List<StateDto>? View { get; set; }
        public Dictionary<string, List<EffectDto>>? Effects { get; set; }
        public int ObserverPid { get; set; }
        public string Mode { get; set; } = "equilibrium";
        public UtilityDto? Utility { get; set; }
        public Dictionary<string, Dictionary<string, double>>? Beliefs { get; set; }
        public Dictionary<string, string>? Actions { get; set; }
        public double Courage { get; set; } = 0.4;
        public int? Patience { get; set; }
    }

    private sealed class StateDto
    {
        public int Pid { get; set; }
        public List<int[]>? KnownDeck { get; set; }
        public List<int[]>? Deck { get; set; }
        public int? DeckCount { get; set; }
        public List<int[]>? Hand { get; set; }
        public int Points { get; set; }
        public int Limit { get; set; } = 21;
        public int Extra { get; set; }
        public string Status { get; set; } = "active";
        public int SoftAces { get; set; }
        public bool GuardUsed { get; set; }
        public bool LimitUsed { get; set; }
        public int LimitTriggers { get; set; }
    }

    private sealed class EffectDto
    {
        public string Name { get; set; } = "";
        public List<int>? Suits { get; set; }
    }

    private sealed class UtilityDto
    {
        public double First { get; set; } = 1.0;
        public double Second { get; set; }
        public double Third { get; set; }
        public double Fourth { get; set; }
        public double Bust { get; set; }
    }

    private sealed class ResponseDto
    {
        public bool Ok { get; set; }
        public string? Error { get; set; }
        public string? RequestId { get; set; }
        public string? Op { get; set; }
        public string? Mode { get; set; }
        public string? Action { get; set; }
        public double ValueIfStand { get; set; }
        public double ValueIfDraw { get; set; }
        public double Value { get; set; }
        public double DrawProb { get; set; }
        public int? Iterations { get; set; }
        public bool? Converged { get; set; }
        public double ElapsedMs { get; set; }
        public Dictionary<string, Dictionary<string, double>>? Beliefs { get; set; }
    }

    public static string Handle(string json)
    {
        var watch = Stopwatch.StartNew();
        string? requestId = null;
        try
        {
            var request = JsonSerializer.Deserialize<RequestDto>(json, Options)
                ?? throw new ArgumentException("请求为空");
            requestId = request.RequestId;
            var response = request.Op.ToLowerInvariant() switch
            {
                "decide" => Decide(request),
                "update_beliefs" => UpdateBeliefs(request),
                _ => throw new ArgumentException($"未知 op: {request.Op}"),
            };
            response.ElapsedMs = Math.Round(watch.Elapsed.TotalMilliseconds, 3);
            return JsonSerializer.Serialize(response, Options);
        }
        catch (Exception error)
        {
            return JsonSerializer.Serialize(
                new ResponseDto
                {
                    Ok = false,
                    Error = $"{error.GetType().Name}: {error.Message}",
                    RequestId = requestId,
                    ElapsedMs = Math.Round(watch.Elapsed.TotalMilliseconds, 3),
                },
                Options);
        }
    }

    private static ResponseDto Decide(RequestDto request)
    {
        var (view, model) = BuildViewAndModel(request);
        var pid = request.ObserverPid;
        var me = view.FirstOrDefault(state => state.Pid == pid)
            ?? throw new ArgumentException($"view 中没有 observer_pid={pid}");
        if (me.Status != Status.Active)
        {
            throw new ArgumentException($"玩家 {pid} 状态为 {me.Status}，当前不能决策");
        }

        var utilities = BuildUtilities(request, view);
        var mode = request.Mode.ToLowerInvariant();
        Decision decision;
        int? iterations = null;
        bool? converged = null;
        if (mode == "baseline")
        {
            var tree = TreeBuilder.Build(me, new VisibleOnlyModel(), view, me.DeckCount <= Solver.ExactDeckSize);
            var policy = Baseline.BuildPolicy(me, tree, view, request.Courage);
            var drawProbability = policy.DrawProb(tree.RootIndex);
            return new ResponseDto
            {
                Ok = true,
                RequestId = request.RequestId,
                Op = "decide",
                Mode = mode,
                Action = drawProbability > 0.5 ? "draw" : "stand",
                ValueIfStand = 0.0,
                ValueIfDraw = 0.0,
                Value = 0.0,
                DrawProb = drawProbability,
            };
        }

        if (mode == "equilibrium")
        {
            var solution = Solver.Solve(
                view, model, utilities: utilities, patience: request.Patience ?? 2,
                maxTreeEdges: LiveMaxTreeEdges);
            decision = Solver.RecommendFromSolution(view, pid, solution, utilities);
            iterations = solution.Iterations;
            converged = solution.Converged;
            return ToDecisionResponse(request, mode, decision, iterations, converged);
        }

        if (mode is "mixture" or "blend")
        {
            var solution = Solver.Solve(
                view, model, utilities: utilities, patience: request.Patience ?? 2,
                maxTreeEdges: LiveMaxTreeEdges);
            var baselineTrees = view
                .Where(state => state.Status != Status.Bust)
                .ToDictionary(
                    state => state.Pid,
                    state => TreeBuilder.Build(
                        state, new VisibleOnlyModel(), view, state.DeckCount <= Solver.ExactDeckSize));
            var fixedBelief = mode == "blend"
                ? OpponentModel.FixedBelief(request.Courage, Simulation.BlendCourage)
                : null;
            var beliefs = ParseBeliefs(request, view, pid);
            decision = Solver.RecommendFromSolution(
                view,
                pid,
                solution,
                utilities,
                (state, postView, others, solved, scratch) => OpponentModel.MixtureDistribution(
                    state,
                    postView,
                    model,
                    solved,
                    baselineTrees,
                    fixedBelief ?? beliefs[state.Pid],
                    others,
                    scratch));
            iterations = solution.Iterations;
            converged = solution.Converged;
            return ToDecisionResponse(request, mode, decision, iterations, converged);
        }

        throw new ArgumentException($"未知 mode: {request.Mode}");
    }

    private static ResponseDto UpdateBeliefs(RequestDto request)
    {
        var (view, model) = BuildViewAndModel(request);
        var pid = request.ObserverPid;
        var actions = request.Actions ?? throw new ArgumentException("update_beliefs 需要 actions");
        var solution = Solver.Solve(
            view, model, utilities: BuildUtilities(request, view), patience: request.Patience ?? 2,
            maxTreeEdges: LiveMaxTreeEdges);
        var baselineTrees = view
            .Where(state => state.Status != Status.Bust)
            .ToDictionary(
                state => state.Pid,
                state => TreeBuilder.Build(
                    state, new VisibleOnlyModel(), view, state.DeckCount <= Solver.ExactDeckSize));
        var beliefs = ParseBeliefs(request, view, pid);
        foreach (var state in view)
        {
            // Only a player who was Active before this turn's action produced a
            // decision; already Stand/Bust players carry no new information.
            if (state.Pid == pid || state.Status != Status.Active)
            {
                continue;
            }

            if (!actions.TryGetValue(state.Pid.ToString(CultureInfo.InvariantCulture), out var action))
            {
                continue;
            }

            if (action is not ("draw" or "stand"))
            {
                throw new ArgumentException($"玩家 {state.Pid} 的动作必须是 draw 或 stand，实际为 {action}");
            }

            if (!beliefs.TryGetValue(state.Pid, out var belief))
            {
                belief = new OpponentBelief();
                beliefs[state.Pid] = belief;
            }

            belief.Update(OpponentModel.ActionLikelihoods(
                state, view, solution, baselineTrees, action == "draw"));
        }

        return new ResponseDto
        {
            Ok = true,
            RequestId = request.RequestId,
            Op = "update_beliefs",
            Mode = "mixture",
            Beliefs = SerializeBeliefs(beliefs),
        };
    }

    private static (PlayerState[] View, KnownEffectsModel Model) BuildViewAndModel(RequestDto request)
    {
        if (request.View is null || request.View.Count == 0)
        {
            throw new ArgumentException("view 不能为空");
        }

        var view = request.View.Select(state =>
        {
            var deck = (state.KnownDeck ?? state.Deck ?? new List<int[]>()).Select(ToCard).ToArray();
            var hand = (state.Hand ?? new List<int[]>()).Select(ToCard).ToArray();
            return new PlayerState(
                state.Pid,
                deck,
                state.DeckCount ?? deck.Length,
                hand,
                state.Points,
                state.Limit,
                state.Extra,
                Enum.Parse<Status>(state.Status, true),
                state.SoftAces,
                state.GuardUsed,
                state.LimitUsed,
                state.LimitTriggers);
        }).ToArray();
        if (view.Select(state => state.Pid).Distinct().Count() != view.Length)
        {
            throw new ArgumentException("view 中 pid 必须唯一");
        }

        var effects = new Dictionary<int, Blessing[]>();
        foreach (var state in view)
        {
            effects[state.Pid] = Array.Empty<Blessing>();
        }

        if (request.Effects is not null)
        {
            foreach (var (key, items) in request.Effects)
            {
                if (!int.TryParse(key, NumberStyles.Integer, CultureInfo.InvariantCulture, out var owner))
                {
                    throw new ArgumentException($"effects 的键必须是 pid，实际为 {key}");
                }

                effects[owner] = items.Select(item =>
                {
                    var blessing = Blessings.Get(item.Name);
                    return item.Suits is { Count: > 0 }
                        ? blessing with { Suits = item.Suits.ToArray() }
                        : blessing;
                }).ToArray();
            }
        }

        var decks = view.ToDictionary(state => state.Pid, state => state.KnownDeck);
        return (view, new KnownEffectsModel(effects, decks));
    }

    private static Card ToCard(int[] values)
    {
        if (values.Length is < 2 or > 4)
        {
            throw new ArgumentException($"卡牌数组长度应为 2~4，实际为 {values.Length}");
        }

        var rank = values[0];
        var suit = values[1];
        var enchant = values.Length > 2 ? values[2] : -1;
        var bonus = values.Length > 3 ? values[3] : 0;
        if (rank is < 0 or > 12 || suit is < 0 or > 3 || enchant is < -1 or > 3)
        {
            throw new ArgumentException($"卡牌编码越界: [{string.Join(",", values)}]");
        }

        return new Card(rank, suit, enchant, bonus);
    }

    private static Dictionary<int, Utility>? BuildUtilities(RequestDto request, PlayerState[] view)
    {
        if (request.Utility is null)
        {
            return null;
        }

        var utility = new Utility(
            request.Utility.First,
            request.Utility.Second,
            request.Utility.Third,
            request.Utility.Fourth,
            request.Utility.Bust);
        return view.ToDictionary(state => state.Pid, _ => utility);
    }

    private static Dictionary<int, OpponentBelief> ParseBeliefs(
        RequestDto request, PlayerState[] view, int observerPid)
    {
        var result = new Dictionary<int, OpponentBelief>();
        foreach (var state in view)
        {
            if (state.Pid == observerPid)
            {
                continue;
            }

            var belief = new OpponentBelief();
            if (request.Beliefs is not null &&
                request.Beliefs.TryGetValue(state.Pid.ToString(CultureInfo.InvariantCulture), out var supplied))
            {
                foreach (var key in belief.Weights.Keys.ToArray())
                {
                    belief.Weights[key] = supplied.TryGetValue(key, out var weight)
                        ? Math.Max(0.0, weight)
                        : 0.0;
                }

                var total = belief.Weights.Values.Sum();
                if (total <= 0.0)
                {
                    throw new ArgumentException($"玩家 {state.Pid} 的后验权重全为 0");
                }

                foreach (var key in belief.Weights.Keys.ToArray())
                {
                    belief.Weights[key] /= total;
                }
            }

            result[state.Pid] = belief;
        }

        return result;
    }

    private static Dictionary<string, Dictionary<string, double>> SerializeBeliefs(
        Dictionary<int, OpponentBelief> beliefs) =>
        beliefs.ToDictionary(
            item => item.Key.ToString(CultureInfo.InvariantCulture),
            item => item.Value.Weights.ToDictionary(pair => pair.Key, pair => pair.Value));

    private static ResponseDto ToDecisionResponse(
        RequestDto request, string mode, Decision decision, int? iterations, bool? converged) =>
        new()
        {
            Ok = true,
            RequestId = request.RequestId,
            Op = "decide",
            Mode = mode,
            Action = decision.Action,
            ValueIfStand = decision.ValueIfStand,
            ValueIfDraw = decision.ValueIfDraw,
            Value = decision.Value,
            DrawProb = decision.DrawProb,
            Iterations = iterations,
            Converged = converged,
        };
}
