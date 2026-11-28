import argparse

from utilities.farming_factory import FarmingFactory
from utilities.indura_farming_logic import InduraFarmer, States
from utilities.indura_link import DEFAULT_PORT


def main():

    parser = argparse.ArgumentParser()
    parser.add_argument("--password", "-p", type=str, default=None, help="Account password")
    parser.add_argument(
        "--indura-diff",
        "-d",
        type=str,
        choices=["extreme", "hell", "chaos"],
        default="chaos",
        help="Difficulty for Indura demon (choices: extreme, hell, chaos)",
    )
    parser.add_argument(
        "--indura-team",
        type=str,
        choices=["fairies", "humans"],
        default="fairies",
        help="Team strategy to use for Indura demon (choices: fairies, humans)",
    )
    parser.add_argument(
        "--time-to-sleep",
        type=float,
        default=9.1,
        help="Seconds to sleep before accepting an invitation (default: 9.1)",
    )
    parser.add_argument(
        "--mode",
        choices=["normal", "anfitrion", "invitado"],
        default="normal",
        help="normal = real-time invites; anfitrion/invitado = 2-account strategy",
    )
    parser.add_argument("--host-ip", type=str, default="", help="Host PC IP (invitado mode)")
    parser.add_argument("--link-port", type=int, default=DEFAULT_PORT, help="Port of the link between the 2 PCs")
    parser.add_argument("--invite-timeout", type=float, default=120, help="Host: seconds before inviting again")
    parser.add_argument("--max-wait", type=float, default=30, help="Host: max minutes to wait for the guest")
    parser.add_argument("--do-dailies", action="store_true", default=False, help="Do dailies (default: False)")
    parser.add_argument(
        "--daily-pvp",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Do daily PVP when dailies run (default: True)",
    )
    args = parser.parse_args()

    if args.mode == "anfitrion":
        from utilities.indura_host_farming_logic import HostStates, InduraHostFarmer

        FarmingFactory.main_loop(
            farmer=InduraHostFarmer,
            starting_state=HostStates.GOING_TO_INDURA,
            indura_difficulty=args.indura_diff,
            link_port=args.link_port,
            invite_timeout=args.invite_timeout,
            max_wait_minutes=args.max_wait,
            do_dailies=args.do_dailies,
            do_daily_pvp=args.daily_pvp,
            password=args.password,
        )
        return

    FarmingFactory.main_loop(
        farmer=InduraFarmer,
        starting_state=States.GOING_TO_DEMONS,
        indura_difficulty=args.indura_diff,
        indura_team=args.indura_team,
        mode=args.mode,
        host_ip=args.host_ip,
        link_port=args.link_port,
        time_to_sleep=0.5 if args.mode == "invitado" else args.time_to_sleep,
        do_dailies=args.do_dailies,
        do_daily_pvp=args.daily_pvp,
        password=args.password,
    )


if __name__ == "__main__":

    main()
