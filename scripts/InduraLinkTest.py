"""Test the network link between the two Indura PCs (host = account 1, guest = account 2)."""

import argparse
import time

from utilities.indura_link import DEFAULT_PORT, LinkServer, local_ips, ping, send_done


def main():
    parser = argparse.ArgumentParser(description="Prueba del enlace Indura entre dos PCs")
    parser.add_argument("--role", choices=["anfitrion", "invitado"], default="anfitrion")
    parser.add_argument("--host-ip", type=str, default="", help="IP de la PC anfitriona (solo para el invitado)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()

    print(f"IPs de esta PC: {', '.join(local_ips()) or 'no encontradas'}")

    if args.role == "anfitrion":
        server = LinkServer(args.port)
        server.start()
        print("Escribe una de las IPs de arriba en la PC del invitado y pulsa INICIAR allí.")
        print("Si Windows pregunta por el firewall, permite el acceso en redes PRIVADAS.\n")
        count = 0
        while True:
            msg = server.wait_for_done(timeout=1)
            if msg:
                count += 1
                print(f"Señales TERMINÉ recibidas: {count}")
        return

    if not args.host_ip:
        print("[ERROR] Escribe la IP de la PC anfitriona.")
        return

    print(f"Probando conexión con el anfitrión {args.host_ip}:{args.port}...")
    if not ping(args.host_ip, args.port):
        print("\n[ERROR] Sin conexión. Revisa:")
        print("  1. Que en la PC anfitriona esté corriendo esta prueba como 'anfitrion'.")
        print("  2. Que la IP sea la correcta y ambas PCs estén en la misma red.")
        print("  3. El firewall de Windows de la PC anfitriona (permitir Python en redes privadas).")
        print("  4. Si es una máquina virtual: red en modo 'Adaptador puente' (Bridged), no NAT.")
        return

    print("Conexión OK. Enviando una señal TERMINÉ de prueba...")
    send_done(args.host_ip, args.port, victory=None, block=True, give_up_after=30)
    time.sleep(0.5)
    print("Prueba completa.")


if __name__ == "__main__":
    main()
