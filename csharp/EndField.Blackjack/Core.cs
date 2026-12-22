namespace EndField.Blackjack;

/// <summary>玩家在轮内的状态。</summary>
public enum Status
{
    Active,
    Stand,
    Bust,
}

/// <summary>
/// 一张牌。Rank: 0=A, 1..9=2..10, 10=J, 11=Q, 12=K；
/// Suit: 0=黑桃, 1=红桃, 2=梅花, 3=方片；Enchant: -1=无, 0=多彩, 1=黄金, 2=回溯, 3=王国。
/// </summary>
public readonly record struct Card(int Rank, int Suit, int Enchant = -1, int Bonus = 0)
{
    public static readonly string[] RankNames =
        { "A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K" };

    public static readonly string[] SuitNames = { "黑桃", "红桃", "梅花", "方片" };

    public static readonly string[] EnchantNames = { "多彩", "黄金", "回溯", "王国" };

    public static readonly string[] SuitCodes = { "S", "H", "C", "D" };

    public int Value => Rank == 0 ? 11 : Rank >= 10 ? 10 : Rank + 1;

    /// <summary>实际计点：牌面基础值加上祝福造成的修正。</summary>
    public int Points => Math.Max(1, Value + Bonus);

    public bool IsNumber => Rank != 0 && Rank < 10;

    public bool IsFace => Rank >= 10;

    public static int RankIndex(string rank) => Array.IndexOf(RankNames, rank);

    public static int SuitIndex(string suit)
    {
        var index = Array.IndexOf(SuitNames, suit);
        return index >= 0 ? index : Array.IndexOf(SuitCodes, suit.ToUpperInvariant());
    }

    public static Card Parse(string text)
    {
        var body = text.Trim();
        var enchant = -1;
        var slash = body.IndexOf('/');
        if (slash >= 0)
        {
            enchant = Array.IndexOf(EnchantNames, body[(slash + 1)..].Trim());
            body = body[..slash];
        }

        var suitText = body.TrimEnd("0123456789AJQK".ToCharArray()).Trim();
        var rankText = body[suitText.Length..].Trim().ToUpperInvariant();
        var rank = RankIndex(rankText);
        var suit = SuitIndex(suitText);
        if (rank < 0 || suit < 0)
        {
            throw new ArgumentException($"无法解析卡牌: {text}");
        }

        return new Card(rank, suit, enchant);
    }

    public static Card[] ParseMany(string text) =>
        text.Split(' ', StringSplitOptions.RemoveEmptyEntries).Select(Parse).ToArray();

    public override string ToString()
    {
        var text = $"{SuitNames[Suit]}{RankNames[Rank]}";
        if (Enchant >= 0)
        {
            text = $"{text}·{EnchantNames[Enchant]}";
        }

        return Bonus != 0 ? $"{text}({Points})" : text;
    }
}

/// <summary>某个玩家的公开状态。牌库与所有效果全员可见。</summary>
public sealed record PlayerState(
    int Pid,
    Card[] KnownDeck,
    int DeckCount,
    Card[] Hand,
    int Points,
    int Limit,
    int Extra,
    Status Status,
    int SoftAces,
    bool GuardUsed = false,
    bool LimitUsed = false,
    int LimitTriggers = 0)
{
    public int UnknownCount => Math.Max(0, DeckCount - KnownDeck.Length);
}

/// <summary>
/// 某个玩家在轮内的搜索状态。PrevSuit / PrevFace 记录本轮上一次抽到的牌（积累、传承的"连续抽到"）；
/// Changed 是 7的挽歌 改过点数的牌下标；Temps / HandTemps 是 一即为三 的临时牌（各附术种类 4 位计数）；
/// Recent / BonusPoints 是 裁军 的手牌队列（打包的最近 3 张）与非手牌点数。
/// </summary>
public readonly record struct Node(
    int Mask,
    int UnknownLeft,
    int Points,
    int SoftAces,
    int Limit,
    int Extra,
    bool GuardUsed = false,
    bool LimitUsed = false,
    int LimitTriggers = 0,
    int PrevSuit = 5,
    bool PrevFace = false,
    int Changed = -1,
    int Temps = 0,
    int HandTemps = 0,
    long Recent = 0,
    int BonusPoints = 0)
{
    // 建树时每个节点与每条边都要查字典，默认的逐字段哈希太慢，这里手写一个。
    public bool Equals(Node other) =>
        Mask == other.Mask && UnknownLeft == other.UnknownLeft && Points == other.Points &&
        SoftAces == other.SoftAces && Limit == other.Limit && Extra == other.Extra &&
        GuardUsed == other.GuardUsed && LimitUsed == other.LimitUsed &&
        LimitTriggers == other.LimitTriggers && PrevSuit == other.PrevSuit &&
        PrevFace == other.PrevFace && Changed == other.Changed && Temps == other.Temps &&
        HandTemps == other.HandTemps && Recent == other.Recent && BonusPoints == other.BonusPoints;

    public override int GetHashCode()
    {
        var hash = Mask;
        hash = hash * 31 + UnknownLeft;
        hash = hash * 31 + Points;
        hash = hash * 31 + SoftAces;
        hash = hash * 31 + Limit;
        hash = hash * 31 + Extra;
        hash = hash * 31 + (GuardUsed ? 1 : 0);
        hash = hash * 31 + (LimitUsed ? 2 : 0);
        hash = hash * 31 + LimitTriggers;
        hash = hash * 31 + PrevSuit;
        hash = hash * 31 + (PrevFace ? 1 : 0);
        hash = hash * 31 + Changed;
        hash = hash * 31 + Temps;
        hash = hash * 31 + HandTemps;
        hash = hash * 31 + (int)Recent;
        hash = hash * 31 + (int)(Recent >> 32);
        return hash * 31 + BonusPoints;
    }
}

/// <summary>一次抽牌的结算结果。After 是抽到的牌经过永久修正（换血/传承/王国/黄金失去附术）后的样子。</summary>
public readonly record struct Outcome(
    int Points,
    int SoftAces,
    int Limit,
    int Extra,
    bool Busted,
    bool GuardUsed = false,
    bool LimitUsed = false,
    int LimitTriggers = 0,
    int PrevSuit = 5,
    bool PrevFace = false,
    int Changed = -1,
    int TempAdded = -1,
    bool AddTemp = false,
    bool Elegy = false,
    bool Discarded = false,
    long Recent = 0,
    int BonusPoints = 0,
    Card? After = null);

/// <summary>名次效用：并列时按所占名次区间取平均，爆牌的对手不占名次。</summary>
public readonly record struct Utility(double First, double Second, double Third, double Fourth, double Bust)
{
    public static readonly Utility WinShare = new(1.0, 0.0, 0.0, 0.0, 0.0);

    public double OfRank(int rank) => rank switch
    {
        1 => First,
        2 => Second,
        3 => Third,
        _ => Fourth,
    };

    public double Tied(int rank, int size)
    {
        var total = 0.0;
        for (var item = rank; item < rank + size; item++)
        {
            total += OfRank(item);
        }

        return total / size;
    }
}
