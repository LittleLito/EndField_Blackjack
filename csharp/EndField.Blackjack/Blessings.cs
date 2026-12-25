namespace EndField.Blackjack;

/// <summary>
/// 一个祝福的完整刻画；未列出的行为表示该祝福不产生该类效果。
/// 经济类（金块、萝卜点）不在单轮模型范围内。
/// </summary>
public sealed record Blessing
{
    public required string Name { get; init; }

    // —— 抽牌时（按牌面）——
    public int Points { get; init; }
    public int Limit { get; init; }
    public int Extra { get; init; }
    public bool NumberOnly { get; init; }
    public bool FaceOnly { get; init; }
    public int MinValue { get; init; }
    public int MaxValue { get; init; }
    public int[] Suits { get; init; } = Array.Empty<int>();
    public string[] DynamicDraw { get; init; } = Array.Empty<string>();
    public int LimitMaxTriggers { get; init; }

    // —— 爆牌时（每轮限一次）——
    public bool BustGuard { get; init; }
    public bool BustGuardExcess { get; init; }
    public bool BustGuardIfLe24 { get; init; }
    public int BustGuardIfExcessGe9 { get; init; }
    public bool BustGuardTo7 { get; init; }
    public int BustLimitBonus { get; init; }

    // —— 轮初 ——
    public int BaseLimit { get; init; }
    public int BaseExtra { get; init; }
    public int LimitPer5Deck { get; init; }
    public int ExtraIfAllFace { get; init; }
    public int ExtraIfAllSameSuit { get; init; }
    public int LimitPer2Suit { get; init; }
    public int ExtraPer2Suit { get; init; }
    public bool NeedsSuitChoice { get; init; }

    // —— 结算 ——
    public int Settle { get; init; }
    public int SettlePerHand { get; init; }
    public int SettlePer5Hand { get; init; }
    public int SettlePer3Deck { get; init; }
    public int SettleFace2Plus { get; init; }
    public int SettleHand15 { get; init; }
    public bool SettleExact21Double { get; init; }
    public bool SettleJqk66 { get; init; }
    public int SettlePerSuit { get; init; }
    public int SettleAllSameSuit { get; init; }
    public string[] SettleOps { get; init; } = Array.Empty<string>();

    // —— 牌库操作 ——
    public string[] AcquireOps { get; init; } = Array.Empty<string>();
    public string[] ShopOps { get; init; } = Array.Empty<string>();
    public string[] RoundStartOps { get; init; } = Array.Empty<string>();
    public string[] DrawOps { get; init; } = Array.Empty<string>();

    // —— 其他 ——
    public bool Additional { get; init; }
    public int HandLimit { get; init; }
    public bool DrawPickOf3 { get; init; }
    public bool DuplicateGained { get; init; }
    public double GainLimitChance { get; init; }
    public bool GainSuitLimit { get; init; }
    public int ShopLimit { get; init; }
    public double PurchaseExtraChance { get; init; }

    public bool Applies(Card card)
    {
        if (NumberOnly && !card.IsNumber)
        {
            return false;
        }

        if (FaceOnly && !card.IsFace)
        {
            return false;
        }

        if (MinValue != 0 && card.Points < MinValue)
        {
            return false;
        }

        if (MaxValue != 0 && card.Points > MaxValue)
        {
            return false;
        }

        if (Suits.Length > 0 && card.Enchant != 0 && Array.IndexOf(Suits, card.Suit) < 0)
        {
            return false;
        }

        return true;
    }
}

/// <summary>55 个祝福的目录与各触发时机的结算函数。</summary>
public static class Blessings
{
    public const int MaxRegular = 4;
    public const int ColorEnchant = 0;
    public const int GoldEnchant = 1;
    public const int RecallEnchant = 2;
    public const int KingdomEnchant = 3;
    public const int NoneSuit = 5;
    public const int ColorSuit = 4;

    /// <summary>一即为三 的临时牌：模拟器随机附术；模型搜索树按"无附术"（下标 PlainTemp）近似。</summary>
    public const int PlainTemp = 4;
    public static readonly string[] TempEnchants = { "多彩", "黄金", "回溯", "王国", "" };

    public static Card To7(Card card) => card with { Rank = 6, Bonus = 0 };

    /// <summary>临时牌：无花色（Suit=-1）、点数 3；kind 0..3 是附术，PlainTemp 表示无附术。</summary>
    public static Card TempCard(int kind) => new(2, -1, kind == PlainTemp ? -1 : kind);

    public static int TempCount(int temps, int kind) => (temps >> (4 * kind)) & 0xF;

    public static bool HasRule(Blessing[] effects, string rule)
    {
        foreach (var effect in effects)
        {
            if (Array.IndexOf(effect.DynamicDraw, rule) >= 0)
            {
                return true;
            }
        }

        return false;
    }

    /// <summary>裁军 的手牌上限（没有则 0）。</summary>
    public static int HandLimitOf(Blessing[] effects)
    {
        var limit = 0;
        foreach (var effect in effects)
        {
            if (effect.HandLimit > 0 && (limit == 0 || effect.HandLimit < limit))
            {
                limit = effect.HandLimit;
            }
        }

        return limit;
    }

    /// <summary>是否需要把"抽到的临时牌"计入手牌：只有检查手牌的祝福需要（裁军 的手牌是 Recent 队列）。</summary>
    public static bool TracksHandTemps(Blessing[] effects)
    {
        if (HandLimitOf(effects) > 0)
        {
            return false;
        }

        foreach (var effect in effects)
        {
            foreach (var rule in effect.DynamicDraw)
            {
                if (rule is "twin" or "hand_all_face")
                {
                    return true;
                }
            }

            if (effect.SettlePerHand != 0 || effect.SettlePer5Hand != 0 || effect.SettleHand15 != 0 ||
                effect.SettleFace2Plus != 0 || effect.SettleJqk66 || effect.SettlePerSuit != 0 ||
                effect.SettleAllSameSuit != 0)
            {
                return true;
            }
        }

        return false;
    }

    /// <summary>
    /// 一张牌被抽到之后的永久牌面修正（与抽牌顺序无关的部分）：7的挽歌改过的牌按 7 点算；
    /// 附术·王国 / 黄金失去附术；换血把点数 ≥5 的数字牌点数 -1（最低到 2）。
    /// </summary>
    public static Card DrawnCard(Card card, Blessing[] effects, bool changed = false)
    {
        if (changed)
        {
            card = To7(card);
        }

        if (card.Enchant == GoldEnchant || card.Enchant == KingdomEnchant)
        {
            card = card with { Enchant = -1 };
        }

        if (HasRule(effects, "bleed") && card.IsNumber && card.Points >= 5)
        {
            card = card with { Bonus = Math.Max(2, card.Points - 1) - card.Value };
        }

        return card;
    }

    /// <summary>裁军 的手牌队列（最多 3 张）打包成 long：每张 18 位（点数 4 / 花色 3 / 附术 3 / 修正 8），张数在 bit 56。</summary>
    public static long EncodeRecent(IReadOnlyList<Card> cards)
    {
        var count = Math.Min(cards.Count, 3);
        long packed = (long)count << 56;
        for (var i = 0; i < count; i++)
        {
            var card = cards[i];
            long value = (uint)card.Rank & 0xF;
            value |= (long)((card.Suit + 1) & 0x7) << 4;
            value |= (long)((card.Enchant + 1) & 0x7) << 7;
            value |= (long)((card.Bonus + 128) & 0xFF) << 10;
            packed |= value << (18 * i);
        }

        return packed;
    }

    public static Card[] DecodeRecent(long packed)
    {
        var count = Math.Min((int)((packed >> 56) & 0x3), 3);
        var cards = new Card[count];
        for (var i = 0; i < count; i++)
        {
            var value = (packed >> (18 * i)) & 0x3FFFF;
            var rank = (int)(value & 0xF);
            var suit = (int)((value >> 4) & 0x7) - 1;
            var enchant = (int)((value >> 7) & 0x7) - 1;
            var bonus = (int)((value >> 10) & 0xFF) - 128;
            cards[i] = new Card(rank, suit, enchant, bonus);
        }

        return cards;
    }

    /// <summary>牌面的确定性排序键（与 Python card_key 的顺序一致，用于入伍检查并列时的裁决）。</summary>
    public static long CardKey(Card card)
    {
        long suitOrder = card.Suit >= 0 && card.Suit < 4 ? card.Suit : 4;
        long enchantOrder = card.Enchant + 1;
        return ((long)card.Rank << 32) | (suitOrder << 24) | (enchantOrder << 16) |
               ((long)(card.Bonus + 32768) & 0xFFFF);
    }

    public static readonly Blessing[] Catalog =
    {
        new() { Name = "众魂", SettleOps = new[] { "enchant_hand" } },
        new() { Name = "忌惮", BaseLimit = -5, Limit = 2, DynamicDraw = new[] { "all_limit" } },
        new() { Name = "簇拥", BaseExtra = 2, SettlePer5Hand = 2 },
        new() { Name = "一即为三", DynamicDraw = new[] { "add_temp" } },
        new() { Name = "双生子", DynamicDraw = new[] { "twin" } },
        new() { Name = "末位之金", SettleHand15 = 10 },
        new() { Name = "换血", DynamicDraw = new[] { "bleed" } },
        new()
        {
            Name = "食腐者", BaseLimit = 2,
            AcquireOps = new[] { "add_10_enchanted" }, ShopOps = new[] { "add_10_enchanted" },
        },
        new() { Name = "歌利亚", BaseLimit = 5, Points = 10, NumberOnly = true },
        new() { Name = "不义之财" },
        new() { Name = "玫瑰回应", BaseLimit = 3, RoundStartOps = new[] { "copy_max_number" } },
        new() { Name = "虚张声势", BaseLimit = 25, Limit = -5 },
        new() { Name = "夺城", Limit = 4, NumberOnly = true, MinValue = 8 },
        new() { Name = "复生", BustLimitBonus = 2 },
        new() { Name = "联姻", SettleFace2Plus = 3, SettleOps = new[] { "random_to_face" } },
        new() { Name = "授勋", ExtraIfAllFace = 1, AcquireOps = new[] { "delete_2_non_face" } },
        new() { Name = "众王之礼", AcquireOps = new[] { "add_2_face_enchanted" } },
        new() { Name = "暴君", BustGuardIfExcessGe9 = 10 },
        new() { Name = "传承", DynamicDraw = new[] { "consecutive_face" } },
        new() { Name = "三位魔王", SettleJqk66 = true },
        new() { Name = "列王", DynamicDraw = new[] { "hand_all_face" }, LimitMaxTriggers = 3 },
        new() { Name = "7的执着", SettleOps = new[] { "enchant_recall" }, ShopOps = new[] { "set_7" } },
        new() { Name = "7的赠物", SettleOps = new[] { "enchant_hand_7_gold" } },
        new()
        {
            Name = "7的引力",
            AcquireOps = new[] { "value_shift" }, ShopOps = new[] { "value_shift" },
        },
        new() { Name = "7的解放", SettleExact21Double = true },
        new() { Name = "7的挽歌", BustGuardIfLe24 = true, BustGuardTo7 = true },
        new() { Name = "7的膨胀", SettleOps = new[] { "all_7" } },
        new() { Name = "扩军", DuplicateGained = true, AcquireOps = new[] { "add_recall_ace" } },
        new() { Name = "新兵训练", BaseLimit = -4, GainLimitChance = 0.5 },
        new() { Name = "入伍检查", DrawPickOf3 = true },
        new() { Name = "精英化", AcquireOps = new[] { "elite" } },
        new() { Name = "兵源完备", LimitPer5Deck = 2 },
        new() { Name = "消耗战", SettlePer3Deck = 1 },
        new()
        {
            Name = "“变彩”", BaseLimit = 1, NeedsSuitChoice = true, ShopLimit = 1,
            AcquireOps = new[] { "suit_one" }, ShopOps = new[] { "suit_one" },
        },
        new() { Name = "“汇聚”", NeedsSuitChoice = true, GainSuitLimit = true },
        new() { Name = "“集群”", SettleAllSameSuit = 6 },
        new() { Name = "“壮大”", Limit = 1, NeedsSuitChoice = true },
        new() { Name = "“同化”", ExtraIfAllSameSuit = 8 },
        new()
        {
            Name = "“分支”", LimitPer2Suit = 1, ExtraPer2Suit = 1, NeedsSuitChoice = true,
        },
        new() { Name = "“积累”", DynamicDraw = new[] { "consecutive_suit" } },
        new() { Name = "花车游行", SettlePerSuit = 1, ShopOps = new[] { "enchant_color" } },
        new() { Name = "绯色之形", Limit = 1, Suits = new[] { 1, 3 } },
        new() { Name = "黑色幽默", Limit = 1, Suits = new[] { 0, 2 } },
        new() { Name = "昭示赤诚", Extra = 1, Suits = new[] { 1 }, SettleOps = new[] { "suit3_color" } },
        new() { Name = "昭示哀悼", Extra = 1, Suits = new[] { 0 }, SettleOps = new[] { "suit3_minus" } },
        new() { Name = "昭示规则", Extra = 1, Suits = new[] { 3 } },
        new() { Name = "昭示奔放", Extra = 1, Suits = new[] { 2 }, SettleOps = new[] { "suit3_ace" } },
        new() { Name = "容器扩张", BaseLimit = 4 },
        new() { Name = "数值膨胀", BaseExtra = 3 },
        new() { Name = "金块增殖" },
        new()
        {
            Name = "永续支票",
            AcquireOps = new[] { "enchant_gold" }, ShopOps = new[] { "enchant_gold" },
        },
        new() { Name = "裁军", Additional = true, HandLimit = 3 },
        new() { Name = "命结", Additional = true, BaseLimit = 3, BustGuardExcess = true },
        new() { Name = "消费主义", Additional = true, PurchaseExtraChance = 0.5 },
        new() { Name = "孤注一掷", Additional = true, BaseLimit = 6, BaseExtra = 6 },
    };

    public static readonly Blessing[] Regular = Catalog.Where(b => !b.Additional).ToArray();

    public static readonly Blessing[] AdditionalPool = Catalog.Where(b => b.Additional).ToArray();

    private static readonly Dictionary<string, Blessing> ByName =
        Catalog.ToDictionary(b => b.Name);

    public static Blessing Get(string name) => ByName[name];

    public static Blessing? DrawBlessing(Random rng, Blessing[] owned, bool additional)
    {
        // 按名字去重：选花色祝福获得后 Suits 会被写入具体花色，record 值比较认不出它与目录里是同一个祝福
        var ownedNames = owned.Select(item => item.Name).ToArray();
        var pool = (additional ? AdditionalPool : Regular).Where(b => !ownedNames.Contains(b.Name)).ToArray();
        return pool.Length == 0 ? null : pool[rng.Next(pool.Length)];
    }

    public static int ChosenSuit(Blessing effect, IReadOnlyList<Card> deck)
    {
        if (deck.Count == 0)
        {
            return 0;
        }

        var counts = new int[4];
        foreach (var card in deck)
        {
            if (card.Suit >= 0 && card.Suit < 4)
            {
                counts[card.Suit]++; // 无花色临时牌（Suit=-1）不计入任何花色
            }
        }

        var best = 0;
        for (var suit = 1; suit < 4; suit++)
        {
            if (counts[suit] > counts[best])
            {
                best = suit;
            }
        }

        return best;
    }

    /// <summary>这张牌是否算作花色 suit：附术·多彩可以被视为任意花色。</summary>
    public static bool InSuit(Card card, int suit) =>
        card.Suit == suit || card.Enchant == ColorEnchant;

    /// <summary>这些牌最多能凑出几种花色：多彩牌各自顶一个还没有的花色；无花色临时牌算一种额外花色。</summary>
    public static int DistinctSuits(IEnumerable<Card> cards)
    {
        var mask = 0;
        var colors = 0;
        var suitless = 0;
        foreach (var card in cards)
        {
            if (card.Enchant == ColorEnchant)
            {
                colors++;
            }
            else if (card.Suit >= 0 && card.Suit < 4)
            {
                mask |= 1 << card.Suit;
            }
            else
            {
                suitless = 1;
            }
        }

        return Math.Min(4, System.Numerics.BitOperations.PopCount((uint)mask) + colors + suitless);
    }

    /// <summary>这些牌是否全部可以视为同一花色（多彩牌可适配任意花色）。</summary>
    public static bool AllSameSuit(IEnumerable<Card> cards)
    {
        var suit = -1;
        foreach (var card in cards)
        {
            if (card.Enchant == ColorEnchant)
            {
                continue;
            }

            if (suit < 0)
            {
                suit = card.Suit;
            }
            else if (card.Suit != suit)
            {
                return false;
            }
        }

        return true;
    }

    /// <summary>把祝福落到选定花色上，并把它带的"变一张牌的花色"操作改写成带花色的形式。</summary>
    public static Blessing WithChosenSuit(Blessing effect, int suit)
    {
        string[] Rewrite(string[] ops) => ops
            .Select(op => op == "suit_one" ? $"suit_one:{suit}" : op)
            .ToArray();

        return effect with
        {
            Suits = new[] { suit },
            AcquireOps = Rewrite(effect.AcquireOps),
            ShopOps = Rewrite(effect.ShopOps),
        };
    }

    /// <summary>把需要选花色的祝福落到具体花色上。</summary>
    public static Blessing[] ResolveSuits(Blessing[] effects, IReadOnlyList<Card> deck)
    {
        var resolved = new Blessing[effects.Length];
        for (var index = 0; index < effects.Length; index++)
        {
            var effect = effects[index];
            // 游戏里由玩家实际选择的花色优先；未提供时才回退到牌库多数花色。
            resolved[index] = effect.NeedsSuitChoice
                ? WithChosenSuit(effect, effect.Suits.Length > 0 ? effect.Suits[0] : ChosenSuit(effect, deck))
                : effect;
        }

        return resolved;
    }

    /// <summary>按 (点数, 花色) 预计算静态抽牌修正 (点数, 上限, 额外点数)；无静态效果时返回 null。</summary>
    public static int[]? DrawTable(Blessing[] effects)
    {
        var hasStatic = effects.Any(e => e.Points != 0 || e.Limit != 0 || e.Extra != 0);
        if (!hasStatic)
        {
            return null;
        }

        // 前 13×4 格按（点数, 花色）；后 13 格给附术·多彩牌（可视为任意花色）
        var table = new int[(13 * 4 + 13) * 3];
        foreach (var effect in effects)
        {
            if (effect.Points == 0 && effect.Limit == 0 && effect.Extra == 0)
            {
                continue;
            }

            for (var rank = 0; rank < 13; rank++)
            {
                for (var suit = 0; suit < 4; suit++)
                {
                    if (!effect.Applies(new Card(rank, suit)))
                    {
                        continue;
                    }

                    var offset = (rank * 4 + suit) * 3;
                    table[offset] += effect.Points;
                    table[offset + 1] += effect.Limit;
                    table[offset + 2] += effect.Extra;
                }

                if (effect.Applies(new Card(rank, 0, ColorEnchant)))
                {
                    var offset = (13 * 4 + rank) * 3;
                    table[offset] += effect.Points;
                    table[offset + 1] += effect.Limit;
                    table[offset + 2] += effect.Extra;
                }
            }
        }

        return table;
    }

    public static Card[] HandOf(PlayerState player, Node node, Blessing[] effects)
    {
        if (HandLimitOf(effects) > 0)
        {
            return DecodeRecent(node.Recent);
        }

        var list = new List<Card>(player.Hand.Length + 4);
        list.AddRange(player.Hand);
        var mask = node.Mask;
        for (var index = 0; index < player.KnownDeck.Length; index++)
        {
            if ((mask >> index & 1) == 1)
            {
                list.Add(DrawnCard(player.KnownDeck[index], effects, node.Changed == index));
            }
        }

        for (var kind = 0; kind < TempEnchants.Length; kind++)
        {
            var count = TempCount(node.HandTemps, kind);
            if (count > 0)
            {
                var card = DrawnCard(TempCard(kind), effects);
                for (var i = 0; i < count; i++)
                {
                    list.Add(card);
                }
            }
        }

        return list.ToArray();
    }

    public static Card[] DeckOf(PlayerState player, Node node)
    {
        var list = new List<Card>();
        for (var index = 0; index < player.KnownDeck.Length; index++)
        {
            if ((node.Mask >> index & 1) == 0)
            {
                list.Add(node.Changed == index ? To7(player.KnownDeck[index]) : player.KnownDeck[index]);
            }
        }

        for (var kind = 0; kind < TempEnchants.Length; kind++)
        {
            var count = TempCount(node.Temps, kind);
            for (var i = 0; i < count; i++)
            {
                list.Add(TempCard(kind));
            }
        }

        return list.ToArray();
    }

    /// <summary>轮初（或轮中）的搜索根节点：带 积累/传承 的上一张牌、裁军 的手牌队列与非手牌点数。</summary>
    public static Node RootNode(PlayerState player, Blessing[] effects)
    {
        var prevSuit = NoneSuit;
        var prevFace = false;
        if (HasRule(effects, "consecutive_suit") || HasRule(effects, "consecutive_face"))
        {
            if (player.Hand.Length > 0)
            {
                var last = player.Hand[^1];
                prevSuit = last.Enchant == ColorEnchant
                    ? ColorSuit
                    : (last.Suit >= 0 && last.Suit < 4 ? last.Suit : NoneSuit);
                prevFace = last.IsFace;
            }
        }

        Card[] recent = Array.Empty<Card>();
        var bonusPoints = 0;
        var handLimit = HandLimitOf(effects);
        if (handLimit > 0 && player.Hand.Length > 0)
        {
            recent = player.Hand[Math.Max(0, player.Hand.Length - handLimit)..];
            var cardsSum = 0;
            var aces = 0;
            foreach (var card in recent)
            {
                cardsSum += card.Points;
                if (card.Rank == 0)
                {
                    aces++;
                }
            }

            var folded = cardsSum - 10 * Math.Max(0, aces - player.SoftAces);
            bonusPoints = player.Points - folded;
        }

        return new Node(
            0, player.UnknownCount, player.Points, player.SoftAces, player.Limit, player.Extra,
            player.GuardUsed, player.LimitUsed, player.LimitTriggers,
            prevSuit, prevFace, -1, 0, 0, EncodeRecent(recent), bonusPoints);
    }

    /// <summary>抽牌时规则标志（由祝福表预计算一次，建树时每条边复用）。</summary>
    public readonly record struct DrawRules(
        bool Twin,
        bool ConsecutiveSuit,
        bool ConsecutiveFace,
        bool HandAllFace,
        int HandAllFaceCap,
        bool Bleed,
        bool AddTemp,
        int HandLimit);

    public static DrawRules RulesOf(Blessing[] effects)
    {
        var twin = false;
        var consecutiveSuit = false;
        var consecutiveFace = false;
        var handAllFace = false;
        var cap = 0;
        var bleed = false;
        var addTemp = false;
        var handLimit = 0;
        foreach (var effect in effects)
        {
            if (effect.HandLimit > 0 && (handLimit == 0 || effect.HandLimit < handLimit))
            {
                handLimit = effect.HandLimit;
            }

            foreach (var rule in effect.DynamicDraw)
            {
                switch (rule)
                {
                    case "twin":
                        twin = true;
                        break;
                    case "consecutive_suit":
                        consecutiveSuit = true;
                        break;
                    case "consecutive_face":
                        consecutiveFace = true;
                        break;
                    case "hand_all_face":
                        handAllFace = true;
                        cap = Math.Max(cap, effect.LimitMaxTriggers);
                        break;
                    case "bleed":
                        bleed = true;
                        break;
                    case "add_temp":
                        addTemp = true;
                        break;
                }
            }
        }

        return new DrawRules(twin, consecutiveSuit, consecutiveFace, handAllFace, cap, bleed, addTemp, handLimit);
    }

    /// <summary>
    /// 一次抽牌的完整结算：祝福抽牌效果 + 牌面附术 + 爆牌处理。
    /// passiveLimit 是其他仍活跃的 忌惮 持有者按"同步抽牌"近似带来的每次抽牌上限 +2；
    /// 模拟器里对手抽牌时直接改所有人的上限，不传这个参数。
    /// </summary>
    public static Outcome ApplyDraw(
        Node node,
        Card card,
        int[]? table,
        Blessing[] effects,
        PlayerState player,
        int passiveLimit = 0) =>
        ApplyDrawCore(node, card, table, effects, player, passiveLimit, RulesOf(effects));

    /// <summary>ApplyDraw 的快路径版本：规则标志由调用方（KnownEffectsModel）预计算。</summary>
    public static Outcome ApplyDrawCore(
        Node node,
        Card card,
        int[]? table,
        Blessing[] effects,
        PlayerState player,
        int passiveLimit,
        in DrawRules rules)
    {
        var handLimit = rules.HandLimit;
        // 抽到后的牌面（永久）：王国/黄金失去附术；换血把点数 ≥5 的数字牌 -1（最低 2）
        var after = card;
        if (after.Enchant == KingdomEnchant || after.Enchant == GoldEnchant)
        {
            after = after with { Enchant = -1 };
        }

        if (rules.Bleed && after.IsNumber && after.Points >= 5)
        {
            after = after with { Bonus = Math.Max(2, after.Points - 1) - after.Value };
        }

        var pointsDelta = 0;
        var limitDelta = 0;
        var extraDelta = 0;
        if (table is not null)
        {
            if (card.Enchant == ColorEnchant)
            {
                var offset = (13 * 4 + card.Rank) * 3;
                pointsDelta = table[offset];
                limitDelta = table[offset + 1];
                extraDelta = table[offset + 2];
            }
            else if (card.Suit >= 0 && card.Suit < 4)
            {
                var offset = (card.Rank * 4 + card.Suit) * 3;
                pointsDelta = table[offset];
                limitDelta = table[offset + 1];
                extraDelta = table[offset + 2];
            }
            else
            {
                // 无花色临时牌（非多彩）：按牌面逐条判断
                foreach (var effect in effects)
                {
                    if (!effect.Applies(card))
                    {
                        continue;
                    }

                    pointsDelta += effect.Points;
                    limitDelta += effect.Limit;
                    extraDelta += effect.Extra;
                }
            }
        }

        // 依赖手牌 / 上一张牌的动态效果（不依赖手牌的玩家不去构造 HandOf）
        var needHand = rules.Twin || rules.HandAllFace;
        var hand = needHand ? HandOf(player, node, effects) : Array.Empty<Card>();
        var dynamicLimit = 0;
        var dynamicExtra = 0;
        var triggers = 0;
        if (rules.Twin)
        {
            if (hand.Any(other => other.Points == after.Points))
            {
                dynamicExtra += 1;
            }
            else
            {
                dynamicLimit += 1;
            }
        }

        var curSuit = card.Enchant == ColorEnchant
            ? ColorSuit
            : (card.Suit >= 0 && card.Suit < 4 ? card.Suit : NoneSuit);
        if (rules.ConsecutiveSuit && node.PrevSuit != NoneSuit &&
            (node.PrevSuit == ColorSuit || curSuit == ColorSuit || node.PrevSuit == curSuit))
        {
            dynamicExtra += 1;
        }

        if (rules.ConsecutiveFace && card.IsFace && node.PrevFace)
        {
            // 传承：连续抽到肖像牌；若它无附术，额外赋予这张牌附术·黄金
            dynamicExtra += 3;
            if (card.Enchant < 0)
            {
                after = after with { Enchant = GoldEnchant };
            }
        }

        // 列王：抽到这张牌后，若手牌中只有肖像牌，本轮上限 +3（每轮限 3 次）。
        // 实机对账（round5 t16→t17）：初始发到 HK 时 +3 已触发，下一次抽到 C2 后不再触发；
        // 因此条件是“抽牌后的手牌”（应包含刚抽到的 after，而不是抽牌前的手牌）。
        if (rules.HandAllFace && hand.Append(after).All(other => other.IsFace))
        {
            var cap = rules.HandAllFaceCap;
            if (cap == 0 || node.LimitTriggers < cap)
            {
                dynamicLimit += 3;
                triggers++;
            }
        }

        var limit = node.Limit + limitDelta + dynamicLimit + passiveLimit;
        var extra = node.Extra + extraDelta + dynamicExtra;
        var limitUsed = node.LimitUsed || limitDelta + dynamicLimit + passiveLimit != 0;
        var limitTriggers = node.LimitTriggers + triggers;

        Card[] recent;
        int bonus;
        int total;
        int aces;
        if (handLimit > 0)
        {
            // 裁军：手牌上限始终为 handLimit 张，抽第 4 张时丢弃第 1 张；点数按手牌实时重算
            var queue = DecodeRecent(node.Recent).ToList();
            queue.Add(after);
            if (queue.Count > handLimit)
            {
                queue.RemoveRange(0, queue.Count - handLimit);
            }

            recent = queue.ToArray();
            bonus = node.BonusPoints + pointsDelta;
            total = bonus;
            aces = 0;
            foreach (var item in recent)
            {
                total += item.Points;
                if (item.Rank == 0)
                {
                    aces++;
                }
            }

            while (total > limit && aces > 0)
            {
                total -= 10;
                aces--;
            }
        }
        else
        {
            recent = Array.Empty<Card>();
            bonus = 0;
            total = node.Points + after.Points + pointsDelta;
            aces = node.SoftAces + (after.Rank == 0 ? 1 : 0);
            while (total > limit && aces > 0)
            {
                total -= 10;
                aces--;
            }
        }

        if (card.Enchant == KingdomEnchant)
        {
            limit += 3;
            while (total > limit && aces > 0)
            {
                total -= 10;
                aces--;
            }
        }

        var prevSuit = rules.ConsecutiveSuit ? curSuit : node.PrevSuit;
        var prevFace = rules.ConsecutiveFace ? card.IsFace : node.PrevFace;

        var busted = total > limit;
        var guardUsed = node.GuardUsed;
        var elegy = false;
        if (busted && !guardUsed)
        {
            foreach (var effect in effects)
            {
                if (effect.BustLimitBonus != 0)
                {
                    limit += effect.BustLimitBonus;
                }
                else if (effect.BustGuardIfExcessGe9 != 0 && total - limit >= 9)
                {
                    limit += effect.BustGuardIfExcessGe9;
                }
                else if (effect.BustGuardIfLe24 && total <= 24)
                {
                    var before = total;
                    total = 21;
                    if (handLimit > 0)
                    {
                        bonus += total - before;
                    }

                    elegy = effect.BustGuardTo7;
                }
                else if (effect.BustGuardExcess)
                {
                    var before = total;
                    total -= limit;
                    if (handLimit > 0)
                    {
                        bonus += total - before;
                    }
                }
                else if (effect.BustGuard)
                {
                    total = limit;
                }
                else
                {
                    continue;
                }

                guardUsed = true;
                while (total > limit && aces > 0)
                {
                    total -= 10;
                    aces--;
                }

                busted = total > limit;
                if (!busted)
                {
                    break;
                }
            }
        }

        var addTemp = rules.AddTemp;
        if (busted && card.Enchant == RecallEnchant)
        {
            // 回溯：丢弃这张牌（不计入连续抽到，也不进手牌队列）
            return new Outcome(
                node.Points, node.SoftAces, limit, extra, false, guardUsed, limitUsed, limitTriggers,
                node.PrevSuit, node.PrevFace, node.Changed, -1, addTemp, false, true,
                node.Recent, node.BonusPoints, card);
        }

        return new Outcome(
            total, aces, limit, extra, busted, guardUsed, limitUsed, limitTriggers,
            prevSuit, prevFace, node.Changed, -1, addTemp && !busted, elegy && !busted, false,
            EncodeRecent(recent), bonus, after);
    }

    /// <summary>每轮开始时的 (上限, 额外点数)，含依赖牌库的祝福。</summary>
    public static (int Limit, int Extra) RoundStartModifiers(Blessing[] effects, IReadOnlyList<Card> deck)
    {
        var limit = 21 + effects.Sum(e => e.BaseLimit);
        var extra = effects.Sum(e => e.BaseExtra);
        foreach (var effect in effects)
        {
            if (effect.LimitPer5Deck != 0)
            {
                limit += effect.LimitPer5Deck * (deck.Count / 5);
            }

            if (effect.ExtraIfAllFace != 0 && deck.Count > 0 && deck.All(card => card.IsFace))
            {
                extra += effect.ExtraIfAllFace * deck.Count;
            }

            if (effect.ExtraIfAllSameSuit != 0 && deck.Count > 0 && AllSameSuit(deck))
            {
                extra += effect.ExtraIfAllSameSuit;
            }

            if (effect.LimitPer2Suit != 0 || effect.ExtraPer2Suit != 0)
            {
                // 花色在获得时已选定并记在祝福上；只有未提供时才回退到牌库多数花色
                var suit = effect.Suits.Length > 0 ? effect.Suits[0] : ChosenSuit(effect, deck);
                var count = deck.Count(card => InSuit(card, suit));
                limit += effect.LimitPer2Suit * (count / 2);
                extra += effect.ExtraPer2Suit * (count / 2);
            }
        }

        return (limit, extra);
    }

    /// <summary>结算分：点数 + 额外点数 + 各祝福的结算加成。</summary>
    public static int SettleScore(Node node, PlayerState player, Blessing[] effects)
    {
        // 裁军 的实时点数已在 ApplyDraw 里按最近 3 张手牌重算，node.Points 就是当前点数
        var hand = HandOf(player, node, effects);
        var deck = DeckOf(player, node);
        var points = node.Points;
        var extra = node.Extra;

        var faceCount = 0;
        var jqkMask = 0;
        foreach (var card in hand)
        {
            if (card.IsFace)
            {
                faceCount++;
            }

            if (card.Rank >= 10)
            {
                jqkMask |= 1 << card.Rank;
            }
        }

        var suitCount = DistinctSuits(hand);
        var sameSuit = AllSameSuit(hand);
        var isJqk = hand.Length == 3 && jqkMask == ((1 << 10) | (1 << 11) | (1 << 12));

        foreach (var effect in effects)
        {
            extra += effect.Settle;
            if (effect.SettlePerHand != 0)
            {
                extra += effect.SettlePerHand * hand.Length;
            }

            if (effect.SettlePer5Hand != 0)
            {
                extra += effect.SettlePer5Hand * (hand.Length / 5);
            }

            if (effect.SettlePer3Deck != 0)
            {
                extra += effect.SettlePer3Deck * (deck.Length / 3);
            }

            if (effect.SettleFace2Plus != 0 && faceCount >= 2)
            {
                extra += effect.SettleFace2Plus;
            }

            if (effect.SettleHand15 != 0 && hand.Length >= 15)
            {
                extra += effect.SettleHand15;
            }

            if (effect.SettlePerSuit != 0)
            {
                extra += effect.SettlePerSuit * suitCount;
            }

            if (effect.SettleAllSameSuit != 0 && hand.Length > 0 && sameSuit)
            {
                extra += effect.SettleAllSameSuit;
            }

            if (effect.SettleExact21Double && node.Points == 21)
            {
                points *= 2;
            }

            if (effect.SettleJqk66 && isJqk)
            {
                points = 66;
            }
        }

        return points + extra;
    }

    /// <summary>对牌库施加祝福带来的操作；hand 是本轮已抽出的牌（结算后已回收进牌库尾部）。</summary>
    public static void ApplyOps(
        string[] ops, Random rng, List<Card> deck, Card[]? hand = null, List<Card>[]? others = null)
    {
        hand ??= Array.Empty<Card>();
        foreach (var op in ops)
        {
            switch (op)
            {
                case "add_10_enchanted":
                    deck.Add(new Card(9, rng.Next(4), rng.Next(4)));
                    break;
                case "add_3_enchanted":
                    deck.Add(new Card(2, rng.Next(4), rng.Next(4)));
                    break;
                case "add_2_face_enchanted":
                    for (var i = 0; i < 2; i++)
                    {
                        deck.Add(new Card(10 + rng.Next(3), rng.Next(4), rng.Next(4)));
                    }

                    break;
                case "add_recall_ace":
                    deck.Add(new Card(0, rng.Next(4), RecallEnchant));
                    break;
                case "add_1_color_ace":
                    deck.Add(new Card(0, rng.Next(4), ColorEnchant));
                    break;
                case "delete_2_non_face":
                    for (var i = 0; i < 2; i++)
                    {
                        var candidates = deck.Select((card, index) => (card, index))
                            .Where(item => !item.card.IsFace).Select(item => item.index).ToArray();
                        if (candidates.Length > 0)
                        {
                            deck.RemoveAt(candidates[rng.Next(candidates.Length)]);
                        }
                    }

                    break;
                case "elite":
                    if (deck.Count >= 12)
                    {
                        for (var i = 0; i < 3; i++)
                        {
                            if (deck.Count > 6)
                            {
                                deck.RemoveAt(rng.Next(deck.Count));
                            }
                        }

                        for (var i = 0; i < 3; i++)
                        {
                            deck.Add(new Card(0, rng.Next(4), rng.Next(4)));
                        }
                    }

                    break;
                case "enchant_gold" when deck.Count > 0:
                {
                    var index = rng.Next(deck.Count);
                    deck[index] = deck[index] with { Enchant = GoldEnchant };
                    break;
                }

                case "enchant_color" when deck.Count > 0:
                {
                    var index = rng.Next(deck.Count);
                    deck[index] = deck[index] with { Enchant = ColorEnchant };
                    break;
                }

                case "enchant_recall" when deck.Count > 0:
                {
                    // 7的执着：手牌中有 7 才给牌库随机 1 张附术·回溯
                    if (!hand.Any(card => card.Rank == 6))
                    {
                        break;
                    }

                    var index = rng.Next(deck.Count);
                    deck[index] = deck[index] with { Enchant = RecallEnchant };
                    break;
                }

                case "set_7" when deck.Count > 0:
                {
                    var index = rng.Next(deck.Count);
                    deck[index] = To7(deck[index]);
                    break;
                }

                case "random_to_face" when deck.Count > 0:
                {
                    // 联姻：只有手牌不足 2 张肖像牌时才把牌库里 1 张变成肖像牌
                    if (hand.Count(card => card.IsFace) >= 2)
                    {
                        break;
                    }

                    var index = rng.Next(deck.Count);
                    deck[index] = deck[index] with { Rank = 10 + rng.Next(3) };
                    break;
                }

                case var suitOp when suitOp.StartsWith("suit_one:") && deck.Count > 0:
                {
                    // 变彩：变成获得时选定的那个花色
                    var suit = int.Parse(suitOp["suit_one:".Length..]);
                    var index = rng.Next(deck.Count);
                    deck[index] = deck[index] with { Suit = suit };
                    break;
                }
                case "value_shift":
                    for (var index = 0; index < deck.Count; index++)
                    {
                        var card = deck[index];
                        // 实机对账（037f：同一张 5♦ 连续两次商店后 5→6→7，之后停在7）：
                        // 7的引力 看的是当前点数 Points（含已有点数修正），不是印刷面值 Value。
                        if (card.IsNumber && card.Points != 7)
                        {
                            deck[index] = card with { Bonus = card.Bonus + (card.Points < 7 ? 1 : -1) };
                        }
                    }

                    break;
                case "copy_max_number":
                    var numbers = deck.Where(card => card.IsNumber).ToArray();
                    if (numbers.Length > 0 && others is not null)
                    {
                        var best = numbers.OrderByDescending(card => card.Points).First();
                        foreach (var other in others)
                        {
                            other.Add(best);
                        }
                    }

                    break;
                case "enchant_hand":
                    if (hand.Length >= 4)
                    {
                        for (var index = Math.Max(0, deck.Count - hand.Length); index < deck.Count; index++)
                        {
                            deck[index] = deck[index] with { Enchant = rng.Next(4) };
                        }
                    }

                    break;
                case "enchant_hand_7_gold":
                    if (hand.Count(card => card.Rank == 6) >= 2)
                    {
                        for (var index = Math.Max(0, deck.Count - hand.Length); index < deck.Count; index++)
                        {
                            if (deck[index].Rank == 6)
                            {
                                deck[index] = deck[index] with { Enchant = GoldEnchant };
                            }
                        }
                    }

                    break;
                case "all_7":
                    if (hand.Length > 0 && hand.All(card => card.Rank == 6))
                    {
                        for (var i = 0; i < 2; i++)
                        {
                            deck.Add(new Card(6, rng.Next(4), rng.Next(4)));
                        }
                    }
                    else
                    {
                        var handSet = new HashSet<Card>(hand);
                        deck.RemoveAll(card => card.Rank != 6 && handSet.Contains(card));
                    }

                    break;
                case "suit3_color" when deck.Count > 0:
                    if (hand.Count(card => InSuit(card, 1)) >= 3)
                    {
                        var index = rng.Next(deck.Count);
                        deck[index] = deck[index] with { Enchant = ColorEnchant };
                    }

                    break;
                case "suit3_minus" when deck.Count > 0:
                    if (hand.Count(card => InSuit(card, 0)) >= 3)
                    {
                        var numberCards = deck.Select((card, index) => (card, index))
                            .Where(item => item.card.IsNumber).Select(item => item.index).ToArray();
                        foreach (var index in numberCards.OrderBy(_ => rng.Next()).Take(2))
                        {
                            deck[index] = deck[index] with { Bonus = deck[index].Bonus - 1 };
                        }
                    }

                    break;
                case "suit3_ace":
                    if (hand.Count(card => InSuit(card, 2)) >= 3)
                    {
                        deck.Add(new Card(0, rng.Next(4), ColorEnchant));
                    }

                    break;
            }
        }
    }
}
