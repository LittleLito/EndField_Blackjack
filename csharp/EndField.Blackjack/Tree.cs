namespace EndField.Blackjack;

/// <summary>某个玩家在当前公开状态下的搜索树（建一次，迭代中反复复用）。</summary>
public sealed class Tree
{
    public required Node Root { get; init; }

    public List<Node> Nodes { get; } = new();

    public Dictionary<Node, int> Index { get; } = new();

    /// <summary>每个节点的子节点；null 表示爆牌。</summary>
    public List<Node?[]> Children { get; } = new();

    public List<double[]> ChildProb { get; } = new();

    public List<int> Score { get; } = new();

    /// <summary>建完后把子节点解析成下标，-1 表示爆牌。</summary>
    public List<int[]> ChildIndex { get; } = new();

    /// <summary>
    /// 去回边后的拓扑序（所有子节点都排在父节点之前）。分布传播/反向归纳/策略估值按它迭代，
    /// 避免深树递归栈溢出（2026-12-21 2M 边预算下实测有数千层深的树）。
    /// </summary>
    public int[] BottomUpOrder { get; set; } = Array.Empty<int>();

    public required bool Deplete { get; init; }

    public int RootIndex => Index[Root];
}

public static class TreeBuilder
{
    /// <summary>裁军 的牌库超过这个张数就不做精确展开（手牌队列让精确树随牌数爆炸：10 张 17 万边、11 张超 30 万边）。</summary>
    public const int HandLimitExactDeckSize = 9;

    /// <summary>裁军 的精确树边数预算：超过就回退近似，避免白费一次注定超预算的大展开。</summary>
    public const int HandLimitMaxEdges = 40_000;

    public static Tree Build(
        PlayerState player,
        IEffectModel model,
        PlayerState[] view,
        bool deplete = true,
        int maxEdges = Solver.MaxTreeEdges)
    {
        var effects = model.EffectsOf(player);
        if (deplete && Blessings.HandLimitOf(effects) > 0)
        {
            if (player.DeckCount > HandLimitExactDeckSize)
            {
                deplete = false;
            }
            else
            {
                maxEdges = Math.Min(maxEdges, HandLimitMaxEdges);
            }
        }

        var root = Blessings.RootNode(player, effects);
        var tree = new Tree { Root = root, Deplete = deplete };
        var sameMasks = BuildSameMasks(player.KnownDeck);
        var stack = new Stack<Node>();
        stack.Push(root);
        long edges = 0;
        while (stack.Count > 0)
        {
            var node = stack.Pop();
            if (tree.Index.ContainsKey(node))
            {
                continue;
            }

            if (edges >= maxEdges)
            {
                if (!deplete)
                {
                    throw new InvalidOperationException($"玩家 {player.Pid} 的搜索树超出 {maxEdges} 边预算");
                }

                return Build(player, model, view, false, Solver.MaxTreeEdges);
            }

            var (children, probabilities) = DrawChildren(player, node, model, view, deplete, sameMasks, effects);
            edges += children.Length;
            tree.Index[node] = tree.Nodes.Count;
            tree.Nodes.Add(node);
            tree.Children.Add(children);
            tree.ChildProb.Add(probabilities);
            tree.Score.Add(model.OnSettle(node, player, view));
            foreach (var child in children)
            {
                if (child is not null && !tree.Index.ContainsKey(child.Value))
                {
                    stack.Push(child.Value);
                }
            }
        }

        PruneBackEdges(tree);

        for (var index = 0; index < tree.Nodes.Count; index++)
        {
            tree.ChildIndex.Add(tree.Children[index]
                .Select(child => child is null ? -1 : tree.Index[child.Value])
                .ToArray());
        }

        tree.BottomUpOrder = BuildBottomUpOrder(tree);
        return tree;
    }

    /// <summary>Kahn 拓扑排序后取逆序：子先于父（多边按出现次数计度）。</summary>
    private static int[] BuildBottomUpOrder(Tree tree)
    {
        var count = tree.Nodes.Count;
        var indegree = new int[count];
        foreach (var children in tree.ChildIndex)
        {
            for (var edge = 0; edge < children.Length; edge++)
            {
                if (children[edge] >= 0)
                {
                    indegree[children[edge]]++;
                }
            }
        }

        var topo = new List<int>(count);
        var queue = new Queue<int>();
        for (var index = 0; index < count; index++)
        {
            if (indegree[index] == 0)
            {
                queue.Enqueue(index);
            }
        }

        while (queue.Count > 0)
        {
            var node = queue.Dequeue();
            topo.Add(node);
            var children = tree.ChildIndex[node];
            for (var edge = 0; edge < children.Length; edge++)
            {
                var child = children[edge];
                if (child >= 0 && --indegree[child] == 0)
                {
                    queue.Enqueue(child);
                }
            }
        }

        if (topo.Count != count)
        {
            throw new InvalidOperationException("搜索树去回边后仍存在环，无法生成拓扑序");
        }

        topo.Reverse();
        return topo.ToArray();
    }

    /// <summary>每张牌在牌库里"与之完全相同"的那些下标（含自己）。</summary>
    private static int[] BuildSameMasks(Card[] deck)
    {
        var masks = new int[deck.Length];
        for (var index = 0; index < deck.Length; index++)
        {
            var mask = 0;
            for (var other = 0; other < deck.Length; other++)
            {
                if (deck[other].Equals(deck[index]))
                {
                    mask |= 1 << other;
                }
            }

            masks[index] = mask;
        }

        return masks;
    }

    /// <summary>
    /// 抽到第 index 张牌后掩码应置位的下标：同一牌型总是占用靠前的下标。
    /// 这样"抽到两张相同牌"的两种顺序会落到同一个节点上，等价状态被合并
    /// （剩余牌库与手牌的多重集相同、点数与标志相同，未来完全一样）。
    /// 有 7的挽歌 改过点数的牌（changed）时按"有效牌面"判断同类。
    /// </summary>
    private static int CanonicalIndex(Card[] deck, int changed, int[] sameMasks, int mask, int index)
    {
        if (changed < 0)
        {
            var same = sameMasks[index];
            var drawn = System.Numerics.BitOperations.PopCount((uint)(mask & same));
            var bits = same;
            for (var step = 0; step < drawn; step++)
            {
                bits &= bits - 1;
            }

            return System.Numerics.BitOperations.TrailingZeroCount((uint)bits);
        }

        Card Effective(int position) => position == changed ? Blessings.To7(deck[position]) : deck[position];

        var target = Effective(index);
        for (var position = 0; position < deck.Length; position++)
        {
            if ((mask >> position & 1) == 1)
            {
                continue;
            }

            if (Effective(position).Equals(target))
            {
                return position;
            }
        }

        return index;
    }

    private static (Node?[] Children, double[] Probabilities) DrawChildren(
        PlayerState player, Node node, IEffectModel model, PlayerState[] view, bool deplete, int[] sameMasks, Blessing[] effects)
    {
        var knownLeft = new List<int>(player.KnownDeck.Length);
        for (var index = 0; index < player.KnownDeck.Length; index++)
        {
            if ((node.Mask >> index & 1) == 0)
            {
                knownLeft.Add(index);
            }
        }

        var tempTotal = 0;
        for (var kind = 0; kind < Blessings.TempEnchants.Length; kind++)
        {
            tempTotal += Blessings.TempCount(node.Temps, kind);
        }

        var total = knownLeft.Count + tempTotal + node.UnknownLeft;
        if (total == 0)
        {
            return (Array.Empty<Node?>(), Array.Empty<double>());
        }

        var recordHandTemps = Blessings.TracksHandTemps(effects);
        if (deplete && node.UnknownLeft == 0 && total >= 12 && model.PickOf3(player))
        {
            // 入伍检查：先按牌种分组（带分支），再做 3 选 1
            var kinds = new List<(Card Card, List<(double Prob, Node? Child)> Branches, double Weight)>();
            foreach (var index in knownLeft)
            {
                var card = index == node.Changed ? Blessings.To7(player.KnownDeck[index]) : player.KnownDeck[index];
                var branches = DrawBranches(player, node, model, view, card, knownLeft, index, -1, sameMasks, recordHandTemps);
                kinds.Add((card, branches, 1.0));
            }

            for (var kind = 0; kind < Blessings.TempEnchants.Length; kind++)
            {
                var count = Blessings.TempCount(node.Temps, kind);
                if (count == 0)
                {
                    continue;
                }

                var card = Blessings.TempCard(kind);
                var branches = DrawBranches(player, node, model, view, card, knownLeft, -1, kind, sameMasks, recordHandTemps);
                kinds.Add((card, branches, count));
            }

            return ChooseOfThree(player, model, view, kinds, total);
        }

        // 快速路径：不为每个牌种分配分支表，直接写 children / probabilities
        var children = new List<Node?>(total);
        var probabilities = new List<double>(total);
        var inverseTotal = 1.0 / total;
        if (deplete)
        {
            foreach (var index in knownLeft)
            {
                var card = index == node.Changed ? Blessings.To7(player.KnownDeck[index]) : player.KnownDeck[index];
                var outcome = model.OnDraw(node, card, player, view);
                var maskIndex = CanonicalIndex(player.KnownDeck, node.Changed, sameMasks, node.Mask, index);
                if (!outcome.Busted && (outcome.Elegy || outcome.AddTemp))
                {
                    // 少见的随机分支（7的挽歌 / 一即为三）：展开成多个结果
                    foreach (var (probability, expanded) in ExpandOutcome(player, node, outcome, knownLeft, index))
                    {
                        children.Add(Advance(node, expanded, maskIndex, true, -1, false, recordHandTemps));
                        probabilities.Add(probability * inverseTotal);
                    }
                }
                else
                {
                    children.Add(Advance(node, outcome, maskIndex, true, -1, false, recordHandTemps));
                    probabilities.Add(inverseTotal);
                }
            }

            for (var kind = 0; kind < Blessings.TempEnchants.Length; kind++)
            {
                var count = Blessings.TempCount(node.Temps, kind);
                if (count == 0)
                {
                    continue;
                }

                var card = Blessings.TempCard(kind);
                var outcome = model.OnDraw(node, card, player, view);
                var share = count * inverseTotal;
                if (!outcome.Busted && (outcome.Elegy || outcome.AddTemp))
                {
                    foreach (var (probability, expanded) in ExpandOutcome(player, node, outcome, knownLeft, -1))
                    {
                        children.Add(Advance(node, expanded, null, true, kind, false, recordHandTemps));
                        probabilities.Add(probability * share);
                    }
                }
                else
                {
                    children.Add(Advance(node, outcome, null, true, kind, false, recordHandTemps));
                    probabilities.Add(share);
                }
            }
        }
        else
        {
            // 有放回近似：按点数分组、去掉附术、不记录消耗与分支
            var grouped = new Dictionary<int, List<int>>();
            var order = new List<int>();
            foreach (var index in knownLeft)
            {
                var rank = player.KnownDeck[index].Rank;
                if (!grouped.TryGetValue(rank, out var list))
                {
                    grouped[rank] = list = new List<int>();
                    order.Add(rank);
                }

                list.Add(index);
            }

            foreach (var rank in order)
            {
                var indices = grouped[rank];
                var card = player.KnownDeck[indices[0]];
                if (card.Enchant >= 0)
                {
                    // 有放回近似下同一张牌可能被反复抽到，一次性附术会无限叠加，故按普通牌处理
                    card = card with { Enchant = -1 };
                }

                var outcome = model.OnDraw(node, card, player, view);
                children.Add(Advance(node, outcome, indices[0], false));
                probabilities.Add(indices.Count * inverseTotal);
            }
        }

        if (node.UnknownLeft > 0)
        {
            var share = node.UnknownLeft * inverseTotal;
            var prior = model.UnknownRankProbs(player);
            var totalPrior = prior.Sum();
            for (var rank = 0; rank < prior.Length; rank++)
            {
                if (prior[rank] <= 0)
                {
                    continue;
                }

                var outcome = model.OnDraw(node, new Card(rank, -1), player, view);
                children.Add(Advance(node, outcome, null, deplete, -1, true));
                probabilities.Add(share * prior[rank] / totalPrior);
            }
        }

        return (children.ToArray(), probabilities.ToArray());
    }

    /// <summary>抽到某一张牌（或某个牌种的临时牌）时的全部分支；概率条件于抽到它（和为 1）。</summary>
    private static List<(double Prob, Node? Child)> DrawBranches(
        PlayerState player, Node node, IEffectModel model, PlayerState[] view, Card card,
        List<int> knownLeft, int index, int tempKind, int[] sameMasks, bool recordHandTemps)
    {
        var branches = new List<(double, Node?)>();
        var outcome = model.OnDraw(node, card, player, view);
        foreach (var (probability, expanded) in ExpandOutcome(player, node, outcome, knownLeft, index))
        {
            int? maskIndex = index >= 0
                ? CanonicalIndex(player.KnownDeck, node.Changed, sameMasks, node.Mask, index)
                : null;
            branches.Add((probability, Advance(node, expanded, maskIndex, true, tempKind, false, recordHandTemps)));
        }

        return branches;
    }

    /// <summary>
    /// 抽牌结果里的随机分支（只用于精确模式）：
    /// 7的挽歌 把牌库随机 1 张牌的点数变为 7（按剩余牌的牌型分支，重复牌合并）；
    /// 一即为三 洗入 1 张点数为 3 的临时牌，模型树里按"无附术"近似（精确做随机附术会让
    /// 王国 临时牌无限续抽、回溯 临时牌成环，状态无界；模拟器里仍按规则随机附术）。
    /// </summary>
    private static List<(double Prob, Outcome Outcome)> ExpandOutcome(
        PlayerState player, Node node, Outcome outcome, List<int> knownLeft, int drawnIndex)
    {
        var branches = new List<(double Prob, Outcome Outcome)> { (1.0, outcome) };
        if (outcome.Busted)
        {
            return branches;
        }

        if (outcome.Elegy)
        {
            var groups = new Dictionary<Card, (int Count, int Rep)>();
            var total = 0;
            foreach (var i in knownLeft)
            {
                if (i == drawnIndex)
                {
                    continue;
                }

                total++;
                var key = player.KnownDeck[i];
                if (groups.TryGetValue(key, out var entry))
                {
                    groups[key] = (entry.Count + 1, entry.Rep);
                }
                else
                {
                    groups[key] = (1, i);
                }
            }

            if (total > 0)
            {
                var expanded = new List<(double Prob, Outcome Outcome)>();
                foreach (var (count, rep) in groups.Values)
                {
                    foreach (var (probability, item) in branches)
                    {
                        expanded.Add((probability * count / total, item with { Changed = rep }));
                    }
                }

                branches = expanded;
            }
        }

        if (outcome.AddTemp)
        {
            for (var i = 0; i < branches.Count; i++)
            {
                branches[i] = (branches[i].Prob, branches[i].Outcome with { TempAdded = Blessings.PlainTemp });
            }
        }

        return branches;
    }

    /// <summary>入伍检查：查看 3 张牌选 1 张，按"抽到后的结算分"最高者选（爆牌计 -1000）。</summary>
    private static (Node?[] Children, double[] Probabilities) ChooseOfThree(
        PlayerState player, IEffectModel model, PlayerState[] view,
        List<(Card Card, List<(double Prob, Node? Child)> Branches, double Weight)> kinds, int total)
    {
        var n = kinds.Count;
        var priorities = new double[n];
        var keys = new long[n];
        var counts = new int[n];
        for (var k = 0; k < n; k++)
        {
            var scoreSum = 0.0;
            var probSum = 0.0;
            foreach (var (probability, child) in kinds[k].Branches)
            {
                probSum += probability;
                scoreSum += probability * (child is null ? -1000.0 : model.OnSettle(child.Value, player, view));
            }

            priorities[k] = probSum > 0 ? scoreSum / probSum : -1e9;
            keys[k] = Blessings.CardKey(kinds[k].Card);
            counts[k] = (int)kinds[k].Weight;
        }

        var chosen = new double[n];
        var denominator = total * (total - 1) * (total - 2) / 6.0;
        for (var i = 0; i < n; i++)
        {
            for (var j = i; j < n; j++)
            {
                for (var k = j; k < n; k++)
                {
                    var ways = 1.0;
                    var zero = false;
                    for (var t = i; t <= k; t++)
                    {
                        if (t != i && t != j && t != k)
                        {
                            continue;
                        }

                        var multiplicity = (i == t ? 1 : 0) + (j == t ? 1 : 0) + (k == t ? 1 : 0);
                        ways *= Choose(counts[t], multiplicity);
                        if (ways == 0)
                        {
                            zero = true;
                            break;
                        }
                    }

                    if (zero)
                    {
                        continue;
                    }

                    var best = i;
                    if (priorities[j] > priorities[best] ||
                        (priorities[j] == priorities[best] && keys[j] < keys[best]))
                    {
                        best = j;
                    }

                    if (priorities[k] > priorities[best] ||
                        (priorities[k] == priorities[best] && keys[k] < keys[best]))
                    {
                        best = k;
                    }

                    chosen[best] += ways / denominator;
                }
            }
        }

        var children = new List<Node?>();
        var probabilities = new List<double>();
        for (var k = 0; k < n; k++)
        {
            if (chosen[k] <= 0)
            {
                continue;
            }

            foreach (var (probability, child) in kinds[k].Branches)
            {
                children.Add(child);
                probabilities.Add(chosen[k] * probability);
            }
        }

        return (children.ToArray(), probabilities.ToArray());
    }

    private static long Choose(int n, int k)
    {
        if (k == 0)
        {
            return 1;
        }

        if (n < k)
        {
            return 0;
        }

        long result = 1;
        for (var i = 1; i <= k; i++)
        {
            result = result * (n - k + i) / i;
        }

        return result;
    }

    private static Node? Advance(
        Node node, Outcome outcome, int? index, bool deplete,
        int tempKind = -1, bool unknown = false, bool recordHandTemps = true)
    {
        if (outcome.Busted)
        {
            return null;
        }

        var changed = outcome.Changed >= 0 ? outcome.Changed : node.Changed;
        if (!deplete)
        {
            // 有放回近似下同一张牌可能被反复抽到，上限/额外点数/软 A 张数都会无界累积
            return new Node(
                node.Mask,
                node.UnknownLeft,
                outcome.Points,
                Math.Min(outcome.SoftAces, Solver.MaxSoftAces),
                node.LimitUsed ? node.Limit : outcome.Limit,
                node.Extra,
                outcome.GuardUsed,
                outcome.LimitUsed,
                node.LimitTriggers,
                outcome.PrevSuit,
                outcome.PrevFace,
                node.Changed,
                node.Temps,
                node.HandTemps,
                outcome.Recent,
                outcome.BonusPoints);
        }

        var temps = node.Temps;
        var handTemps = node.HandTemps;
        if (tempKind >= 0)
        {
            temps -= 1 << (4 * tempKind);
            if (recordHandTemps)
            {
                handTemps += 1 << (4 * tempKind);
            }
        }

        if (outcome.TempAdded >= 0)
        {
            temps += 1 << (4 * outcome.TempAdded);
        }

        if (index is null)
        {
            return new Node(
                node.Mask,
                node.UnknownLeft - (unknown ? 1 : 0),
                outcome.Points,
                outcome.SoftAces,
                outcome.Limit,
                outcome.Extra,
                outcome.GuardUsed,
                outcome.LimitUsed,
                outcome.LimitTriggers,
                outcome.PrevSuit,
                outcome.PrevFace,
                changed,
                temps,
                handTemps,
                outcome.Recent,
                outcome.BonusPoints);
        }

        return new Node(
            node.Mask | (1 << index.Value),
            node.UnknownLeft,
            outcome.Points,
            outcome.SoftAces,
            outcome.Limit,
            outcome.Extra,
            outcome.GuardUsed,
            outcome.LimitUsed,
            outcome.LimitTriggers,
            outcome.PrevSuit,
            outcome.PrevFace,
            changed,
            temps,
            handTemps,
            outcome.Recent,
            outcome.BonusPoints);
    }

    /// <summary>
    /// 去掉回边，让搜索树保持无环。有放回近似下牌不会被消耗，爆牌保护类效果（命结把点数改成
    /// 超出上限的部分、7的挽歌把点数设回 21）可能让状态回到树上已有的节点形成环。
    /// </summary>
    private static void PruneBackEdges(Tree tree)
    {
        var back = new List<(int Node, int Edge)>();
        CollectBackEdges(tree, tree.RootIndex, back);
        foreach (var group in back.GroupBy(item => item.Node))
        {
            var dropped = group.Select(item => item.Edge).ToHashSet();
            var children = tree.Children[group.Key];
            var probabilities = tree.ChildProb[group.Key];
            var keptChildren = new List<Node?>();
            var keptProbabilities = new List<double>();
            for (var edge = 0; edge < children.Length; edge++)
            {
                if (dropped.Contains(edge))
                {
                    continue;
                }

                keptChildren.Add(children[edge]);
                keptProbabilities.Add(probabilities[edge]);
            }

            var total = keptProbabilities.Sum();
            tree.Children[group.Key] = keptChildren.ToArray();
            tree.ChildProb[group.Key] = total > 0
                ? keptProbabilities.Select(value => value / total).ToArray()
                : Array.Empty<double>();
        }
    }

    /// <summary>
    /// DFS 找回边。显式栈实现：2M 边预算下可能出现数千层深的树，递归 DFS 会栈溢出
    /// （2026-12-21 oracle-vs-baseline 2000 局评测在 CollectBackEdges 递归 2761 层崩溃）。
    /// </summary>
    private static void CollectBackEdges(Tree tree, int rootIndex, List<(int Node, int Edge)> back)
    {
        var color = new Dictionary<int, int> { [rootIndex] = 1 };
        var stack = new Stack<(int Node, int Edge)>();
        stack.Push((rootIndex, 0));
        while (stack.Count > 0)
        {
            var (node, edge) = stack.Pop();
            var children = tree.Children[node];
            if (edge >= children.Length)
            {
                color[node] = 2;
                continue;
            }

            stack.Push((node, edge + 1));
            var child = children[edge];
            if (child is null)
            {
                continue;
            }

            var childIndex = tree.Index[child.Value];
            var state = color.TryGetValue(childIndex, out var value) ? value : 0;
            if (state == 1)
            {
                back.Add((node, edge));
            }
            else if (state == 0)
            {
                color[childIndex] = 1;
                stack.Push((childIndex, 0));
            }
        }
    }
}
