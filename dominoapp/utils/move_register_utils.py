from dominoapp.serializers import CreateMoveRegister
from dominoapp.models import MoveRegister
import logging
logger = logging.getLogger('django')

def count_board_tiles(board: str | None) -> int:
    if not board:
        return 0
    return len([tile for tile in board.split(',') if tile])

def split_move_registers_by_game(moves) -> list[list[MoveRegister]]:
    """
    Divide una secuencia ascendente de MoveRegister en juegos/partidas.

    Prioridad:
    - game_session_id: identifica una partida iniciada (fuente exacta).
    - Fallback legacy (registros sin session_id): se infiere por reinicio
      de tablero/marcadores o cambio de game_number.
    """
    games = []
    current_game = []
    last_game_number = None
    last_session_id = None
    last_board_len = 0
    last_score = (0, 0)

    for move in moves:
        board_len = count_board_tiles(move.board_in_game)
        score = (move.score_team1 or 0, move.score_team2 or 0)
        session_id = getattr(move, "game_session_id", None)

        board_restarted = board_len > 0 and (
            board_len == 1 or board_len < last_board_len
        )
        score_restarted = score == (0, 0) and last_score != (0, 0)

        if session_id or last_session_id:
            starts_new_game = (
                not current_game
                or move.game_number != last_game_number
                or session_id != last_session_id
            )
        else:
            starts_new_game = (
                not current_game
                or move.game_number != last_game_number
                or board_restarted
                or score_restarted
            )

        if starts_new_game:
            if current_game:
                games.append(current_game)
            current_game = [move]
        else:
            current_game.append(move)

        last_game_number = move.game_number
        last_session_id = session_id
        last_board_len = board_len
        last_score = score

    if current_game:
        games.append(current_game)

    return games

def movement_register(game_id: int, player_id: int, tile:str, players_id:list[int], automatic=False, game_session_id=None)-> MoveRegister:
    move_register = CreateMoveRegister(data={
        "game":game_id,
        "player_move": player_id,
        "tile_move": tile,
        "players_in_game": players_id,
        "play_automatic": automatic,
        "game_session_id": game_session_id
    })

    try:
        move_register.is_valid(raise_exception=True)
        return move_register.save()
    except Exception as error:
        logger.critical(f'Ocurrio una excepcion creando el registro en el juego,\n error: {str(error)}')
        return None