"""Indura 2-account strategy, HOST side (account 1).

Cycle:
    0. Only after the daily reset: Death Match is locked ("Death Match Unlocked 0%"). Enter -> Summoning Battle
       -> Auto Clear (Auto Use Settings, MAX, Start Auto Clear!) -> close "Quest Info". The game then goes back to
       the Death Match screen by itself.
    1. Battle -> Daily -> Death Match -> Indura of Retribution -> difficulty card -> "Proceed to Death Match?" OK
    2. Lobby: invite the only player in Favorites and keep the panel open until it shows "Participating"
    3. Press our "Preparation Complete". "Death Match Start" only appears once BOTH players are ready: press it
    4. In battle: ESC -> forfeit -> OK. We're back on the Death Match screen with Indura available again
    5. Wait for the guest's DONE signal, then start again from 1

The guest runs `InduraFarmer` in "invitado" mode, which accepts the invite, fights, and sends the signals.
"""

import time
from enum import Enum

import utilities.vision_images as vio
from utilities.demon_farming_logic import IDemonFarmer
from utilities.general_farmer_interface import IFarmer
from utilities.indura_link import DEFAULT_PORT, LinkServer
from utilities.logging_utils import LoggerWrapper
from utilities.utilities import capture_window, click_im, find, find_and_click, press_key

logger = LoggerWrapper(name="InduraHostLogger", log_to_file=False)


class HostStates(Enum):
    GOING_TO_INDURA = 0
    LOBBY = 1
    BATTLE = 2
    WAITING_FOR_GUEST = 3


class InduraHostFarmer(IDemonFarmer):
    """Opens Indura, invites the guest, forfeits, and waits for the guest to finish."""

    cycles = 0
    guest_wins = 0
    guest_losses = 0

    _STAGE_CARDS = {
        "extreme": vio.indura_stage_extreme,
        "hell": vio.indura_stage_hell,
        "chaos": vio.indura_stage_chaos,
    }

    def __init__(
        self,
        battle_strategy=None,
        starting_state=HostStates.GOING_TO_INDURA,
        indura_difficulty: str = "chaos",
        link_port: int = DEFAULT_PORT,
        invite_timeout: float = 120.0,
        max_wait_minutes: float = 30.0,
        do_dailies=False,
        do_daily_pvp=True,
        password: str | None = None,
        **_ignored,
    ):
        super().__init__(
            battle_strategy=battle_strategy,
            starting_state=starting_state,
            demon_to_farm=vio.indura_demon,
            do_dailies=do_dailies,
            do_daily_pvp=do_daily_pvp,
            password=password,
        )
        if indura_difficulty not in self._STAGE_CARDS:
            raise RuntimeError(f"Unknown Indura difficulty: {indura_difficulty}")

        self.indura_difficulty = indura_difficulty
        self.invite_timeout = invite_timeout
        self.max_wait_seconds = max_wait_minutes * 60

        # Only one link server per process, even if the farmer instance gets restarted
        if not hasattr(InduraHostFarmer, "link"):
            InduraHostFarmer.link = LinkServer(link_port)
            InduraHostFarmer.link.start()
        self.link: LinkServer = InduraHostFarmer.link

        self._reset_lobby()
        self.wait_started_at = time.time()
        # Until when we're unlocking Death Match (set when the locked screen shows up after the daily reset)
        self.unlocking_until = 0.0
        self.auto_clear_started_at = 0.0
        print(f"ANFITRIÓN: abriremos Indura en {indura_difficulty} e invitaremos al favorito.")

    def exit_message(self):
        print(
            f"Ciclos completados: {InduraHostFarmer.cycles} "
            f"(el invitado ganó {InduraHostFarmer.guest_wins}, perdió {InduraHostFarmer.guest_losses})."
        )

    def _reset_lobby(self):
        self.invited_at: float | None = None
        self.guest_joined = False
        self.host_ready = False
        self.last_seen_lobby = time.time()
        self.hex_missing_since: float | None = None

    # ------------------------------------------------------------------ 1. menus
    def going_to_indura_state(self):
        screenshot, window_location = capture_window()

        if find(vio.demons_auto, screenshot):
            self.current_state = HostStates.BATTLE
            print(f"Pasando al estado {self.current_state.name}.")
            return

        if self._in_lobby(screenshot):
            self._enter_lobby()
            return

        if self._handle_daily_reset_entrypoint(screenshot, window_location):
            if IFarmer.do_dailies:
                logger.info("We entered the daily reset state!")
            return

        # Death Match locked (daily reset): unlock it with an Auto Clear of Summoning Battle
        if self._unlock_death_match(screenshot, window_location):
            return

        # "Proceed to Death Match?" -> OK
        if find(vio.indura_proceed_dialog, screenshot, threshold=0.8):
            # Long wait: during the loading the stage is still visible and must not be clicked again
            find_and_click(vio.ok_main_button, screenshot, window_location, threshold=0.7, sleep_time=4)
            return

        # Indura stage: click the difficulty card (a 2nd click on the selected card opens the dialog)
        if find(vio.indura_stage_title, screenshot, threshold=0.8):
            card = self._STAGE_CARDS[self.indura_difficulty]
            find_and_click(card, screenshot, window_location, threshold=0.8, sleep_time=1.5)
            return

        # Death Match screen -> Indura of Retribution
        if find_and_click(vio.indura_death_match_card, screenshot, window_location, threshold=0.8, sleep_time=1.5):
            return

        # Daily tab -> Death Match
        if find_and_click(vio.death_match, screenshot, window_location, threshold=0.8, sleep_time=1):
            return

        # Battle menu -> Daily
        if find_and_click(vio.daily_tab, screenshot, window_location, threshold=0.8, sleep_time=1):
            return

        if find_and_click(vio.ok_main_button, screenshot, window_location, threshold=0.7, sleep_time=1):
            return

        # Tavern -> Battle
        find_and_click(vio.battle_menu, screenshot, window_location, threshold=0.6, sleep_time=1)

    # ------------------------------------------------------------------ 0. unlock Death Match
    # From the centre of the "Auto Use Settings" text to its checkbox
    _AUTO_USE_CHECKBOX_OFFSET = (-86, 0)

    def _unlock_death_match(self, screenshot, window_location) -> bool:
        """Handle the Summoning Battle screens that unlock Death Match. True if this step acted (or is waiting)."""
        now = time.time()

        # "Quest Info" pop-up (the daily Summoning Battle quest completed): close it
        if find_and_click(vio.quest_info_popup, screenshot, window_location, threshold=0.8, sleep_time=1.5):
            return True

        # Locked screen: "Death Match Unlocked 0%" -> Enter
        if find(vio.death_match_locked, screenshot, threshold=0.8):
            if now >= self.unlocking_until:
                print("Death Match está bloqueado (reinicio diario). Desbloqueándolo con Summoning Battle...")
            self.unlocking_until = now + 600
            find_and_click(vio.death_match_locked_enter, screenshot, window_location, threshold=0.8, sleep_time=3)
            return True

        if now >= self.unlocking_until:
            return False

        # Back on the Death Match screen: unlocked
        if find(vio.indura_death_match_card, screenshot, threshold=0.8):
            print("Death Match desbloqueado.")
            self.unlocking_until = 0.0
            return False

        # Auto Clear window: "Auto Use Settings" checked -> MAX -> Start Auto Clear!
        label = vio.auto_clear_use_settings_label.find(screenshot, threshold=0.8)
        if label.size:
            if not find(vio.auto_clear_use_settings_checked, screenshot, threshold=0.85):
                x, y, w, h = label[0] if label.ndim > 1 else label
                box = (
                    int(x + w / 2 + self._AUTO_USE_CHECKBOX_OFFSET[0]),
                    int(y + h / 2 + self._AUTO_USE_CHECKBOX_OFFSET[1]),
                )
                click_im(box, window_location)
                time.sleep(1)
                return True
            find_and_click(vio.auto_clear_max, screenshot, window_location, threshold=0.8, sleep_time=0.5)
            screenshot, window_location = capture_window()
            if find_and_click(vio.auto_clear_start, screenshot, window_location, threshold=0.8, sleep_time=3):
                self.auto_clear_started_at = time.time()
                print("Auto Clear de Summoning Battle iniciado.")
            return True

        # Summoning Battle team screen -> Auto Clear. Not again for a minute after starting one: the button stays
        # visible behind the ticket animation and a 2nd press would launch another Auto Clear
        if now - self.auto_clear_started_at > 60 and find_and_click(
            vio.summoning_auto_clear, screenshot, window_location, threshold=0.8, sleep_time=1.5
        ):
            return True

        # Results / animations: the game returns to Death Match by itself, don't click anything meanwhile
        return True

    # ------------------------------------------------------------------ 2-3. lobby
    def _enter_lobby(self):
        self._reset_lobby()
        self.link.clear()  # Signals from an older cycle must not start this one
        self.current_state = HostStates.LOBBY
        print(f"Pasando al estado {self.current_state.name}.")

    @staticmethod
    def _in_lobby(screenshot) -> bool:
        """'Set-Team' is always in the lobby, with or without the guest (the invite hexagon is not)."""
        return find(vio.lobby_set_team, screenshot, threshold=0.8) or find(vio.death_match_start, screenshot)

    def _mark_guest_joined(self, reason: str):
        if not self.guest_joined:
            self.guest_joined = True
            print(f"El invitado entró a la sala ({reason}).")

    def lobby_state(self):
        screenshot, window_location = capture_window()
        now = time.time()
        self.keep_alive(60, reason="esperando al invitado en la sala")

        if find(vio.demons_auto, screenshot) or find(vio.skip, screenshot, threshold=0.6):
            self.current_state = HostStates.BATTLE
            print(f"Pasando al estado {self.current_state.name}.")
            return

        # The guest's farmer also says READY over the LAN: a 2nd proof that it is in the lobby
        if self.link.poll("ready"):
            self._mark_guest_joined("señal LISTO")

        # ---- Invite panel open
        if find(vio.invite_close, screenshot, threshold=0.8):
            self.last_seen_lobby = now
            if not find(vio.invite_favorites_title, screenshot, threshold=0.8):
                find_and_click(vio.invite_favorites_tab, screenshot, window_location, threshold=0.8, sleep_time=1)
            elif find(vio.invite_friend_participating, screenshot, threshold=0.8):
                self._mark_guest_joined("Participating")
                find_and_click(vio.invite_close, screenshot, window_location, threshold=0.8, sleep_time=1)
            elif find_and_click(vio.invite_friend_button, screenshot, window_location, threshold=0.8, sleep_time=1):
                self.invited_at = now
                self.link.announce_invite()  # The guest checks its Inbox when it hears about it
                print("Invitación enviada al favorito. Esperando a que entre...")
            elif find(vio.invite_friend_inviting, screenshot, threshold=0.8):
                # Keep the panel open until 'Participating', unless the invite expired
                if self.invited_at is None:
                    self.invited_at = now
                if now - self.invited_at > self.invite_timeout:
                    print(f"El invitado no entró en {self.invite_timeout:.0f}s, cerramos para invitar otra vez...")
                    self.invited_at = now
                    find_and_click(vio.invite_close, screenshot, window_location, threshold=0.8, sleep_time=1)
            else:
                find_and_click(vio.invite_close, screenshot, window_location, threshold=0.8, sleep_time=1)
            return

        # ---- Lobby
        if not self._in_lobby(screenshot):
            if now - self.last_seen_lobby > 10:
                print("Ya no estamos en la sala, volviendo a los menús...")
                self.current_state = HostStates.GOING_TO_INDURA
            return
        self.last_seen_lobby = now

        if not self.guest_joined:
            if find_and_click(vio.lobby_invite_button, screenshot, window_location, threshold=0.85, sleep_time=1.5):
                self.hex_missing_since = None
                return
            # With a 2nd player in the lobby the hexagon buttons disappear
            self.hex_missing_since = self.hex_missing_since or now
            if now - self.hex_missing_since > 3:
                self._mark_guest_joined("hay un 2º jugador en la sala")
            return

        # Our own "Preparation Complete"
        if find_and_click(vio.preparation_incomplete, screenshot, window_location, threshold=0.8, sleep_time=1):
            self.host_ready = True
            return

        # Only shows up once both players are ready
        if find_and_click(vio.death_match_start, screenshot, window_location, sleep_time=3):
            print("¡Los dos listos, empezando la pelea!")

    # ------------------------------------------------------------------ 4. forfeit
    def battle_state(self):
        screenshot, window_location = capture_window()

        if find(vio.forfeit_party_dialog, screenshot, threshold=0.8) or find(
            vio.abandon_battle_dialog, screenshot, threshold=0.8
        ):
            find_and_click(vio.ok_main_button, screenshot, window_location, threshold=0.7, sleep_time=2)
            self._start_waiting()
            return

        if find_and_click(vio.skip, screenshot, window_location, threshold=0.6, sleep_time=0.5):
            return

        if find(vio.demons_auto, screenshot):
            press_key("esc")
            time.sleep(2)  # Let the abandon dialog open before looking again (a 2nd ESC would close it)
            return

        # Already back on the Death Match / stage screen
        if find(vio.indura_death_match_card, screenshot, threshold=0.8) or find(
            vio.indura_stage_title, screenshot, threshold=0.8
        ):
            self._start_waiting()

    # ------------------------------------------------------------------ 5. wait for the guest
    def _start_waiting(self):
        self.wait_started_at = time.time()
        self.current_state = HostStates.WAITING_FOR_GUEST
        print("Nos rendimos. Esperando la señal TERMINÉ del invitado...")

    def waiting_for_guest_state(self):
        self.keep_alive(60, reason="esperando la señal del invitado")
        msg = self.link.wait_for("done", timeout=2)
        if msg:
            InduraHostFarmer.cycles += 1
            victory = msg.get("victory")
            if victory:
                InduraHostFarmer.guest_wins += 1
                print("[CLEAR]")
            elif victory is False:
                InduraHostFarmer.guest_losses += 1
                print("[LOSS]")
            print(
                f"Ciclo {InduraHostFarmer.cycles} completo "
                f"(invitado: {InduraHostFarmer.guest_wins} victorias, {InduraHostFarmer.guest_losses} derrotas). "
                "Abriendo Indura otra vez..."
            )
            self.current_state = HostStates.GOING_TO_INDURA
            return

        waited = time.time() - self.wait_started_at
        if waited > self.max_wait_seconds:
            print(f"[WARN] Sin señal del invitado en {waited / 60:.0f} min. Abriendo Indura otra vez de todos modos.")
            self.current_state = HostStates.GOING_TO_INDURA

    # ------------------------------------------------------------------ main loop
    def run(self):
        print(f"Indura ANFITRIÓN, empezando en {self.current_state}.")
        self.run_state_loop(
            {
                HostStates.GOING_TO_INDURA: self.going_to_indura_state,
                HostStates.LOBBY: self.lobby_state,
                HostStates.BATTLE: self.battle_state,
                HostStates.WAITING_FOR_GUEST: self.waiting_for_guest_state,
            },
            login_return_state=HostStates.GOING_TO_INDURA,
            sleep_seconds=0.3,
        )
