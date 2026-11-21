"""The firewall inside the container: per user, with nftables `meta skuid` (the components
share one network namespace).

The agents reach the internet and the container's DNS resolver, nothing else: not
loopback (the server's TOC port, whose sign-on takes any name; the management API; the MCP
ports), not the container's own addresses, not private, shared, link-local or multicast
ones (the host, the LAN, pasta's link to the host). The server user (cima) answers clients
and talks over loopback; it starts no other connection. The provider check (cima_acp) runs
as the agent's user, so it needs no more.
"""

import ipaddress

TABLE = "cima"
PRIVATE4 = ["0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
            "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/4", "240.0.0.0/4"]
PRIVATE6 = ["::1/128", "fc00::/7", "fe80::/10", "ff00::/8", "::ffff:0:0/96"]


def resolvers(path="/etc/resolv.conf"):
    out = []
    try:
        with open(path) as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[0] == "nameserver":
                    try:
                        out.append(ipaddress.ip_address(parts[1].split("%")[0]))
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def ruleset(agent_uids, server_uid, dns=()):
    agents = ", ".join(str(u) for u in sorted(agent_uids))
    rules = []
    for r in dns:                       # the resolver, whatever its address (Docker's is
        fam = "ip" if r.version == 4 else "ip6"     # 127.0.0.11, and its port is NATed)
        rules.append("%s daddr %s accept" % (fam, r))
    rules += ["fib daddr type local reject",
              "ip daddr { %s } reject" % ", ".join(PRIVATE4),
              "ip6 daddr { %s } reject" % ", ".join(PRIVATE6),
              "accept"]
    server = ["ct state established,related accept", 'oifname "lo" accept', "reject"]

    def chain(name, head, body):
        return ("\tchain %s {\n" % name + ("\t\t%s\n" % head if head else "")
                + "".join("\t\t%s\n" % r for r in body) + "\t}\n")
    return ("table inet %s\ndelete table inet %s\ntable inet %s {\n" % (TABLE, TABLE, TABLE)
            + chain("output", "type filter hook output priority filter; policy accept;",
                    ["meta skuid { %s } jump agents" % agents,
                     "meta skuid %d jump server" % server_uid])
            + chain("agents", None, rules)
            + chain("server", None, server)
            + "}\n")
