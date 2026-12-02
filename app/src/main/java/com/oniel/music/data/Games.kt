package com.oniel.music.data

/** Guess the Song: one game against a friend, as the list shows it. */
data class GameSummary(
    val id: String,
    val opponentId: String,
    val opponentName: String,
    val rounds: Int,
    /** "your-turn", "waiting" (you're done, they aren't) or "done". */
    val status: String,
    val iChallenged: Boolean,
    val myAnswered: Int,
    val theirAnswered: Int,
    val myScore: Int,
    val theirScore: Int,
    /** "win", "loss", "draw" once both finished, else null. */
    val result: String?,
    /** ISO time the game ends (48 hours after the challenge). */
    val expiresAt: String? = null,
    /** Ended by running out of time rather than both playing. */
    val expired: Boolean = false,
    /** "song" (Guess the Song) or "cover" (Cover Reveal). */
    val kind: String = "song",
    /** Against SpinUs Bot: no XP, not in records. */
    val practice: Boolean = false
)

/** What a round was, shown once you've answered: song or album, with its art. */
data class GameReveal(val title: String, val subtitle: String, val imageId: String?, val imageTag: String?)

/** Wins / losses / draws against one friend. */
data class GameRecord(val friendId: String, val name: String, val wins: Int, val losses: Int, val draws: Int)

data class GamesOverview(
    val games: List<GameSummary>,
    val records: List<GameRecord>,
    val myTurn: Int,
    /** New games you can still start today, per game ("song" / "cover"). */
    val left: Map<String, Int> = emptyMap()
)

data class GameOption(val title: String, val artist: String)

data class GameAnswer(val choice: Int, val ms: Int, val correct: Boolean)

data class GameRound(
    val index: Int,
    val options: List<GameOption>,
    val answered: Boolean,
    val mine: GameAnswer?,
    /** Right option (only once you've answered). */
    val answer: Int?,
    val track: Track?,
    val theirs: GameAnswer?,
    /** "me", "them", "tie" or null (not decided yet / nobody right). */
    val winner: String?,
    /** "song", or for Cover Reveal "album" / "artist" (what to name). */
    val question: String = "song",
    val reveal: GameReveal? = null
)

data class GameDetail(val summary: GameSummary, val clipMs: Int, val maxMs: Int, val rounds: List<GameRound>)

data class GameAnswerResult(
    val mine: GameAnswer,
    val answer: Int,
    val track: Track?,
    val theirs: GameAnswer?,
    val winner: String?,
    val finished: Boolean,
    val reveal: GameReveal? = null
)
