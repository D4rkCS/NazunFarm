"""Indura demon farmer.

It reuses the shared demon flow from `demon_farming_logic.IDemonFarmer` (waiting for invites, preparation,
reading the result), and owns everything that is specific to Indura:
    * the menu path to reach Indura (`going_to_demons_state`)
    * the difficulty selection (`select_difficulty`)
    * the inviting-team check (`on_invite_found`)
    * the custom card-playing fighter (`start_fight`)

Modes:
    * "normal":   look for real-time invites (Join Real-time), as always
    * "invitado": 2-account strategy, GUEST side. Stay idle, accept the host's invite, fight, and send the
                  READY / DONE signals to the host over the LAN (see `indura_link.py` and
                  `indura_host_farming_logic.py` for the host side)
"""

import threading
import time

import numpy as np
import utilities.vision_images as vio
from utilities.coordinates import Coordinates
from utilities.demon_farming_logic import IDemonFarmer, States, logger
from utilities.general_farmer_interface import IFarmer
from utilities.general_fighter_interface import IBattleStrategy, IFighter
from utilities.indura_fighter import InduraFighter
from utilities.indura_fighting_strategies import InduraBattleStrategy
from utilities.indura_link import DEFAULT_PORT, InviteWatcher, ping, send_done, send_ready
from utilities.utilities import capture_window, click_im, crop_region, display_image, drag_im, find, find_and_click

__all__ = ["InduraFarmer", "States"]


class InduraFarmer(IDemonFarmer):
    """Farms Indura in real-time demon fights, with our own card-playing fighter."""

    stats_label = " Indura"

    # Stats about the inviting teams
    total_non_fairies = 0
    wins_non_fairies = 0
    current_team_non_fairy = False

    def __init__(
        self,
        battle_strategy: IBattleStrategy = None,
        starting_state=States.GOING_TO_DEMONS,
        time_to_sleep=9.3,
        do_dailies=False,
        do_daily_pvp=True,
        password: str | None = None,
        indura_difficulty: str = "chaos",
        indura_team: str = "fairies",
        mode: str = "normal",
        host_ip: str = "",
        link_port: int = DEFAULT_PORT,
    ):
        super().__init__(
            battle_strategy=battle_strategy,
            starting_state=starting_state,
            demon_to_farm=vio.indura_demon,
            time_to_sleep=time_to_sleep,
            do_dailies=do_dailies,
            do_daily_pvp=do_daily_pvp,
            password=password,
        )

        self.indura_difficulty = indura_difficulty
        self.indura_team = indura_team
        self.fighter: IFighter = InduraFighter(
            battle_strategy=self._resolve_indura_strategy(),
            callback=None,  # No need to use a fight complete callback for this
        )
        self.indura_fight_thread: threading.Thread | None = None

        # 2-account strategy (guest side)
        self.mode = mode
        self.host_ip = host_ip
        self.link_port = link_port
        self.ready_sent = False
        self.inbox_opened_at = 0.0
        self.next_inbox_check = 0.0
        # Result of the last fight, waiting to be sent as DONE once we're fully out of the battle
        self.pending_done: bool | None = None
        # Until when we look in the Inbox for the invite (set when the host announces one)
        self.inbox_wanted_until = 0.0
        self.invite_watcher: InviteWatcher | None = None
        if self.is_guest:
            if not host_ip:
                raise RuntimeError("Modo invitado: falta la IP del anfitrión.")
            if ping(host_ip, link_port):
                print(f"INVITADO: conectado con el anfitrión {host_ip}:{link_port}.")
            else:
                print(f"[WARN] INVITADO: el anfitrión {host_ip}:{link_port} no responde todavía; reintentaremos.")
            self.invite_watcher = InviteWatcher(host_ip, link_port)
            print(f"INVITADO: esperaremos la invitación del anfitrión y pelearemos con el equipo {self.indura_team}.")
        else:
            print(f"Farmearemos Indura en {self.indura_difficulty} con la estrategia del equipo {self.indura_team}.")

    @property
    def is_guest(self) -> bool:
        return self.mode == "invitado"

    def _resolve_indura_strategy(self) -> type[IBattleStrategy]:
        """Resolve the configured Indura strategy, falling back to fairies if humans cannot load."""
        if self.indura_team == "fairies":
            return InduraBattleStrategy

        if self.indura_team == "humans":
            try:
                from utilities.indura_human_fighting_strategies import (
                    InduraHumanBattleStrategy,
                )

                return InduraHumanBattleStrategy
            except Exception as exc:
                print(f"[AVISO] No se pudo cargar la estrategia de humanos ({exc}). Se usará la de hadas (fairies).")
                self.indura_team = "fairies"
                return InduraBattleStrategy

        raise RuntimeError(f"Unknown Indura team: {self.indura_team}")

    # ------------------------------------------------------------------ menu path
    def going_to_demons_state(self):
        """Go to the Indura page. This is the place to update when the game menus change."""
        if self.is_guest:
            # The guest doesn't navigate anywhere: it just waits for the host's invite
            self.ready_sent = False
            self.current_state = States.LOOKING_FOR_DEMON
            return

        screenshot, window_location = capture_window()

        if find(vio.demons_auto, screenshot):
            self.current_state = States.FIGHTING_DEMON
            print("Seguimos en la pelea.")

        if find(vio.preparation_incomplete, screenshot):
            self.current_state = States.READY_TO_FIGHT
            print(f"Pasando al estado {self.current_state.name}.")
            return

        # If we see a 'CANCEL', we're already waiting for an invite
        if find(vio.cancel_realtime, screenshot):
            self.current_state = States.LOOKING_FOR_DEMON
            print(f"Pasando al estado {self.current_state.name}.")
            return

        if self._handle_daily_reset_entrypoint(screenshot, window_location):
            if IFarmer.do_dailies:
                logger.info("We entered the daily reset state!")
            return

        # Deepest screen first: on "Real-time Join Request" pick Indura + difficulty and press OK
        if find(vio.rt_join_request_title, screenshot, threshold=0.8):
            self.join_indura_realtime(window_location)
            return

        # Click OK if we see it (not the green OK of the join request screen, handled above)
        if find(vio.ok_main_button, screenshot):
            find_and_click(vio.ok_main_button, screenshot, window_location, threshold=0.7, sleep_time=1)
            return

        # Death Match screen -> "Join Real-time"
        if find_and_click(vio.real_time, screenshot, window_location, threshold=0.7, sleep_time=1):
            return

        # Daily tab of the Battle menu -> "Death Match"
        if find_and_click(vio.death_match, screenshot, window_location, threshold=0.8, sleep_time=1):
            return

        # Battle menu -> "Daily" tab
        if find_and_click(vio.daily_tab, screenshot, window_location, threshold=0.8, sleep_time=1):
            return

        # Tavern -> "Battle"
        find_and_click(vio.battle_menu, screenshot, window_location, threshold=0.6, sleep_time=1)

    # Where each difficulty card is and which way to swipe the cards when it is not visible
    _DIFFICULTY_CARDS = {
        "extreme": (vio.indura_extreme_card, "right"),
        "hell": (vio.indura_hell_card, "left"),
        "chaos": (vio.indura_chaos_card, "left"),
    }
    _SWIPE_Y = 540
    _SWIPE_LEFT = ((420, _SWIPE_Y), (60, _SWIPE_Y))
    _SWIPE_RIGHT = ((60, _SWIPE_Y), (420, _SWIPE_Y))

    def join_indura_realtime(self, window_location):
        """On the 'Real-time Join Request' screen: Indura tab -> difficulty card -> OK."""
        if self.indura_difficulty not in self._DIFFICULTY_CARDS:
            raise RuntimeError(f"Unknown Indura difficulty: {self.indura_difficulty}")

        # 1. Indura tab (clicking it again when it's already selected is harmless)
        screenshot, window_location = capture_window()
        find_and_click(vio.indura_demon, screenshot, window_location, threshold=0.8, sleep_time=1)

        # 2. Difficulty card, swiping the cards if it isn't on screen yet
        if not self.select_difficulty(window_location):
            print(f"Todavía no aparece la carta {self.indura_difficulty}, reintentando...")
            return

        # 3. Green OK -> we should land in the real-time waiting screen (CANCEL)
        screenshot, window_location = capture_window()
        find_and_click(vio.rt_join_ok, screenshot, window_location, threshold=0.8, sleep_time=2)

    def select_difficulty(self, window_location) -> bool:
        """Click on the Indura difficulty card. Returns True if it was clicked."""
        card, swipe_direction = self._DIFFICULTY_CARDS[self.indura_difficulty]

        for attempt in range(3):
            screenshot, window_location = capture_window()
            if find_and_click(card, screenshot, window_location, threshold=0.8, sleep_time=0.5):
                return True

            # Only swipe while the "Real-time Join Request" window is open: without it, the swipe start point
            # lands on the Death Match "Indura of Retribution" card and enters Indura as if we were the host
            if not find(vio.rt_join_request_title, screenshot, threshold=0.8):
                print("La ventana 'Real-time Join Request' ya no está abierta; no deslizamos y volvemos a empezar.")
                return False

            start, end = self._SWIPE_LEFT if swipe_direction == "left" else self._SWIPE_RIGHT
            drag_im(start, end, window_location)
            time.sleep(1)

        return False

    # ------------------------------------------------------------------ invites
    # From the centre of an invite row's "Indura of Retribution" text to that row's "Accept" button
    _ROW_ACCEPT_OFFSET = (194, 27)

    def looking_for_demon_state(self):
        if not self.is_guest:
            return super().looking_for_demon_state()

        # Guest: the invite is accepted from the Inbox (pop-ups may be muted with "Reject battle invitations"):
        # Inbox -> Invites tab -> Indura row "Accept" -> "Accept Invitation" -> lobby
        screenshot, window_location = capture_window()
        now = time.time()
        self.keep_alive(60, reason="esperando la invitación del anfitrión")

        # The host tells us when it invited us: look in the Inbox for the next minute
        if self.invite_watcher is not None and self.invite_watcher.take_new_invite():
            self.inbox_wanted_until = now + 60
            self.next_inbox_check = min(self.next_inbox_check, now)

        if find(vio.demons_auto, screenshot):
            self.current_state = States.FIGHTING_DEMON
            print(f"Pasando al estado {self.current_state.name}.")
            return

        if (
            find(vio.demons_loading_screen, screenshot)
            or find(vio.preparation_incomplete, screenshot, threshold=0.8)
            or find(vio.lobby_set_team, screenshot, threshold=0.8)
        ):
            self.current_state = States.READY_TO_FIGHT
            print(f"Pasando al estado {self.current_state.name}.")
            return

        # "<host> is inviting you to Death Match!" -> Accept Invitation
        if find(vio.invite_popup_death_match, screenshot, threshold=0.8):
            if find_and_click(vio.invite_popup_accept, screenshot, window_location, threshold=0.85, sleep_time=3):
                print("INVITADO: invitación de Indura aceptada.")
                self.inbox_wanted_until = 0.0
                # The inbox stays on screen while the lobby loads: don't close or reopen it meanwhile
                self.inbox_opened_at = time.time() + 15
                self.next_inbox_check = time.time() + 15
            return

        # Invites list with the Indura invite: press THAT row's Accept (never the other invites, e.g. events)
        row = vio.invite_row_indura.find(screenshot, threshold=0.8)
        if row.size:
            self._accept_indura_row(row, screenshot, window_location)
            return

        # Inbox open
        if find(vio.invite_close, screenshot, threshold=0.8):
            if find_and_click(vio.inbox_invites_tab, screenshot, window_location, threshold=0.8, sleep_time=1.5):
                self.inbox_opened_at = now
                return
            # No Indura invite yet (it can take a moment to arrive): close and look again in a few seconds
            if now - self.inbox_opened_at > 5:
                find_and_click(vio.invite_close, screenshot, window_location, threshold=0.8, sleep_time=1)
                self.next_inbox_check = now + 5
            return

        # Close leftovers from the previous fight while we wait
        if find_and_click(vio.ok_main_button, screenshot, window_location, threshold=0.7, sleep_time=1):
            return

        # Fully out of the battle (the Inbox button is back): now the host may open Indura again
        if self.pending_done is not None and find(vio.inbox_icon, screenshot, threshold=0.8):
            print("INVITADO: fuera de la pelea, avisando al anfitrión que terminamos.")
            send_done(self.host_ip, self.link_port, victory=self.pending_done)
            self.pending_done = None
            self.inbox_wanted_until = 0.0  # Wait for the host's next invite announce
            self.next_inbox_check = now + 5  # The host needs a moment to open Indura and invite us
            return

        # Open the Inbox ONLY after the host announced an invite (an announce that arrives while we're busy
        # stays pending in the InviteWatcher, so nothing is lost by not checking on our own)
        wanted = now < self.inbox_wanted_until
        if wanted and now >= self.next_inbox_check and find_and_click(
            vio.inbox_icon, screenshot, window_location, threshold=0.8, sleep_time=1.5
        ):
            self.inbox_opened_at = now

    def _accept_indura_row(self, row, screenshot, window_location):
        x, y, w, h = row[0] if row.ndim > 1 else row
        target = (int(x + w / 2 + self._ROW_ACCEPT_OFFSET[0]), int(y + h / 2 + self._ROW_ACCEPT_OFFSET[1]))

        # Snap to the real Accept button of that row if we can see it
        rects, _ = vio.invite_row_accept.find_all_rectangles(screenshot, threshold=0.8)
        if rects is not None and len(rects):
            centres = [(int(rx + rw / 2), int(ry + rh / 2)) for rx, ry, rw, rh in rects]
            best = min(centres, key=lambda c: abs(c[1] - target[1]))
            if abs(best[1] - target[1]) < 20:
                target = best

        print(f"INVITADO: aceptando la invitación de Indura en {target}.")
        click_im(target, window_location)
        time.sleep(2)

    def ready_to_fight_state(self):
        if not self.is_guest:
            return super().ready_to_fight_state()

        screenshot, _ = capture_window()
        about_to_ready = find(vio.preparation_incomplete, screenshot, threshold=0.8)
        super().ready_to_fight_state()
        if about_to_ready and not self.ready_sent:
            self.ready_sent = True
            send_ready(self.host_ip, self.link_port)

    def on_invite_found(self):
        """Check the inviting team (only used for stats for now)."""
        InduraFarmer.current_team_non_fairy = False
        time.sleep(2)
        screenshot, _ = capture_window()
        if not self._is_indura_team_valid(screenshot, debug=False):
            InduraFarmer.current_team_non_fairy = True
            InduraFarmer.total_non_fairies += 1

    def _is_indura_team_valid(self, screenshot: np.ndarray, debug=False) -> bool:
        """Evaluate if the inviting team is good enough for Indura"""
        if self.indura_difficulty == "extreme":
            # Allow any team in Extreme difficulty
            return True

        team_invite_region = crop_region(screenshot, Coordinates.get_coordinates("team_invite_region"))
        valid = find(vio.lancelot_unit, team_invite_region, threshold=0.7) and find(
            vio.alpha_unit, team_invite_region, threshold=0.7
        )
        if debug and not valid:
            display_image(screenshot, title="Inviting team is not good enough")
        return valid

    # ------------------------------------------------------------------ fight
    def start_fight(self, screenshot: np.ndarray, window_location):
        """Start our own Indura fighter thread instead of clicking AUTO."""
        if self.indura_fight_thread is None or not self.indura_fight_thread.is_alive():
            self.fighter.prepare_for_new_fight()
            self.indura_fight_thread = threading.Thread(target=self.fighter.run, daemon=True)
            self.indura_fight_thread.start()
            print("¡Peleador de Indura iniciado!")
            IDemonFarmer.auto = True
            IDemonFarmer.sent_emoji = False

    def on_fight_finished(self, victory: bool):
        if self.is_guest:
            # Don't tell the host yet: DONE goes out once the Inbox button is visible again
            self.ready_sent = False
            self.pending_done = bool(victory)
        if victory and InduraFarmer.current_team_non_fairy:
            InduraFarmer.wins_non_fairies += 1
        InduraFarmer.current_team_non_fairy = False

    # ------------------------------------------------------------------ main loop
    def run(self):
        print(f"Farmeando Indura, empezando en el estado {self.current_state.name}.")

        def fighting_demon_state():
            self.fighting_demon_state()
            time.sleep(0.2)

        self.run_state_loop(
            {
                States.GOING_TO_DEMONS: self.going_to_demons_state,
                States.LOOKING_FOR_DEMON: self.looking_for_demon_state,
                States.READY_TO_FIGHT: self.ready_to_fight_state,
                States.FIGHTING_DEMON: fighting_demon_state,
            },
            login_return_state=States.GOING_TO_DEMONS,
            sleep_seconds=0.01,
        )
