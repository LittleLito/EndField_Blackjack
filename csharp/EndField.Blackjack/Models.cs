namespace EndField.Blackjack;

/// <summary>规则模型接口：建树时每次抽牌与结算都经它结算。</summary>
public interface IEffectModel
{
    Outcome OnDraw(Node node, Card card, PlayerState player, PlayerState[] view);

    /// <summary>该节点的结算分（点数 + 额外点数 + 结算加成）。</summary>
    int OnSettle(Node node, PlayerState player, PlayerState[] view);

    /// <summary>未知牌的点数先验（全员可见规则下牌库内容已知，通常用不到）。</summary>
    double[] UnknownRankProbs(PlayerState player);

    /// <summary>该玩家本轮的祝福（用于建根节点、手牌跟踪等）。</summary>
    Blessing[] EffectsOf(PlayerState player);

    /// <summary>该玩家是否持有 入伍检查（抽牌时查看 3 张选 1 张）。</summary>
    bool PickOf3(PlayerState player);
}

/// <summary>全员可见时的模型：祝福按玩家效果表，附术按牌面。</summary>
public sealed class KnownEffectsModel : IEffectModel
{
    private readonly Dictionary<int, Blessing[]> _effects = new();
    private readonly Dictionary<int, int[]?> _tables = new();
    private readonly Dictionary<int, (int[]? Table, Blessing[] Effects, Blessings.DrawRules Rules, bool Pick3)> _byPid = new();
    private readonly Dictionary<int, int> _settleFast = new();
    private readonly int[] _allLimitPids;

    // 忌惮 的"其他活跃持有者"每次抽牌 +2 的近似：同一个 view 只算一次
    private PlayerState[]? _cachedView;
    private Dictionary<int, int>? _passiveByPid;

    public KnownEffectsModel(Dictionary<int, Blessing[]> effects, Dictionary<int, Card[]>? decks = null)
    {
        decks ??= new Dictionary<int, Card[]>();
        var allLimit = new List<int>();
        foreach (var (pid, value) in effects)
        {
            var deck = decks.TryGetValue(pid, out var cards) ? cards : Array.Empty<Card>();
            var resolved = Blessings.ResolveSuits(value, deck);
            _effects[pid] = resolved;
            _tables[pid] = Blessings.DrawTable(resolved);
            _byPid[pid] = (_tables[pid], resolved, Blessings.RulesOf(resolved), resolved.Any(e => e.DrawPickOf3));
            if (Blessings.HasRule(resolved, "all_limit"))
            {
                allLimit.Add(pid);
            }

            // 结算只依赖点数/额外点数/固定加成的玩家走快路径，免去每个节点的 HandOf/DeckOf 分配
            var settleFast = true;
            var constant = 0;
            foreach (var effect in resolved)
            {
                constant += effect.Settle;
                if (effect.SettlePerHand != 0 || effect.SettlePer5Hand != 0 || effect.SettlePer3Deck != 0 ||
                    effect.SettleFace2Plus != 0 || effect.SettleHand15 != 0 || effect.SettlePerSuit != 0 ||
                    effect.SettleAllSameSuit != 0 || effect.SettleExact21Double || effect.SettleJqk66)
                {
                    settleFast = false;
                }
            }

            if (settleFast)
            {
                _settleFast[pid] = constant;
            }
        }

        _allLimitPids = allLimit.ToArray();
    }

    public Blessing[] EffectsOf(int pid) =>
        _effects.TryGetValue(pid, out var effects) ? effects : Array.Empty<Blessing>();

    public Blessing[] EffectsOf(PlayerState player) => EffectsOf(player.Pid);

    public bool PickOf3(PlayerState player) =>
        _byPid.TryGetValue(player.Pid, out var entry) && entry.Pick3;

    public int[]? TableOf(int pid) => _tables.TryGetValue(pid, out var table) ? table : null;

    // 建树时每条边都会走到这里：把该玩家的表、效果与规则标志合成一次查找
    public Outcome OnDraw(Node node, Card card, PlayerState player, PlayerState[] view)
    {
        if (!_byPid.TryGetValue(player.Pid, out var entry))
        {
            entry = (null, Array.Empty<Blessing>(), default, false);
        }

        // 忌惮（其他人持有的、仍活跃的）：按"同步抽牌"近似，我每次抽牌也让他们各 +2 上限
        var passive = 0;
        if (_allLimitPids.Length > 0)
        {
            if (!ReferenceEquals(view, _cachedView))
            {
                _cachedView = view;
                _passiveByPid = new Dictionary<int, int>();
                foreach (var pid in _effects.Keys)
                {
                    var sum = 0;
                    foreach (var holder in _allLimitPids)
                    {
                        if (holder == pid)
                        {
                            continue;
                        }

                        var other = Array.Find(view, state => state.Pid == holder);
                        if (other is null || other.Status == Status.Active)
                        {
                            sum += 2;
                        }
                    }

                    _passiveByPid[pid] = sum;
                }
            }

            if (_passiveByPid!.TryGetValue(player.Pid, out var value))
            {
                passive = value;
            }
        }

        return Blessings.ApplyDrawCore(node, card, entry.Table, entry.Effects, player, passive, entry.Rules);
    }

    public int OnSettle(Node node, PlayerState player, PlayerState[] view) =>
        _settleFast.TryGetValue(player.Pid, out var constant)
            ? node.Points + node.Extra + constant
            : Blessings.SettleScore(node, player, EffectsOf(player.Pid));

    public double[] UnknownRankProbs(PlayerState player) => UniformRankProbs;

    internal static readonly double[] UniformRankProbs = Enumerable.Repeat(1.0 / 13, 13).ToArray();
}

/// <summary>只按标准牌面结算，不计任何祝福与附术（游戏显示的爆牌概率用它）。</summary>
public sealed class VisibleOnlyModel : IEffectModel
{
    public Outcome OnDraw(Node node, Card card, PlayerState player, PlayerState[] view)
    {
        var points = node.Points + card.Value;
        var aces = node.SoftAces + (card.Rank == 0 ? 1 : 0);
        while (points > node.Limit && aces > 0)
        {
            points -= 10;
            aces--;
        }

        return new Outcome(points, aces, node.Limit, node.Extra, points > node.Limit);
    }

    public int OnSettle(Node node, PlayerState player, PlayerState[] view) => node.Points + node.Extra;

    public double[] UnknownRankProbs(PlayerState player) => KnownEffectsModel.UniformRankProbs;

    public Blessing[] EffectsOf(PlayerState player) => Array.Empty<Blessing>();

    public bool PickOf3(PlayerState player) => false;
}

/// <summary>节点 -> 抽牌概率；按节点下标索引。</summary>
public sealed class Policy
{
    private readonly double[] _draw;

    public Policy(double[] draw) => _draw = draw;

    public double DrawProb(int nodeIndex) => _draw[nodeIndex];

    public static Policy FromNodes(Tree tree, Func<Node, double> rule)
    {
        var draw = new double[tree.Nodes.Count];
        for (var index = 0; index < tree.Nodes.Count; index++)
        {
            draw[index] = rule(tree.Nodes[index]);
        }

        return new Policy(draw);
    }
}
