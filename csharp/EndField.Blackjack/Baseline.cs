namespace EndField.Blackjack;

/// <summary>基线策略：按游戏显示的爆牌概率 + 勇气值决定抽牌。</summary>
public static class Baseline
{
    /// <summary>该节点抽一张牌后立即爆牌的概率（按建树所用的模型）。</summary>
    public static double BustProbability(Tree tree, int index)
    {
        var children = tree.ChildIndex[index];
        var total = 0.0;
        for (var child = 0; child < children.Length; child++)
        {
            if (children[child] < 0)
            {
                total += tree.ChildProb[index][child];
            }
        }

        return total;
    }

    /// <summary>游戏内显示的爆牌概率：只按当前点数、上限和牌库计算，不计任何祝福与附术。</summary>
    public static double RawBustProbability(int points, int softAces, int limit, IReadOnlyList<Card> cards)
    {
        if (cards.Count == 0)
        {
            return 0.0;
        }

        var busts = 0;
        foreach (var card in cards)
        {
            var total = points + card.Value;
            var aces = softAces + (card.Rank == 0 ? 1 : 0);
            while (total > limit && aces > 0)
            {
                total -= 10;
                aces--;
            }

            if (total > limit)
            {
                busts++;
            }
        }

        return (double)busts / cards.Count;
    }

    /// <summary>是否存在未爆牌、已停牌且点数（含额外点数）更高者。</summary>
    public static bool StandsAhead(Node node, PlayerState me, PlayerState[] view)
    {
        var myScore = node.Points + node.Extra;
        return view.Any(other => other.Pid != me.Pid && other.Status == Status.Stand
            && other.Points + other.Extra > myScore);
    }

    public static Policy BuildPolicy(PlayerState me, Tree tree, PlayerState[] view, double courage)
    {
        var draw = new double[tree.Nodes.Count];
        for (var index = 0; index < tree.Nodes.Count; index++)
        {
            if (tree.ChildIndex[index].Length == 0)
            {
                draw[index] = 0.0;
                continue;
            }

            var probability = BustProbability(tree, index);
            if (probability <= 0.0)
            {
                draw[index] = 1.0;
            }
            else if (probability >= 1.0)
            {
                draw[index] = 0.0;
            }
            else if (StandsAhead(tree.Nodes[index], me, view))
            {
                draw[index] = 1.0;
            }
            else
            {
                draw[index] = probability <= courage ? 1.0 : 0.0;
            }
        }

        return new Policy(draw);
    }
}
