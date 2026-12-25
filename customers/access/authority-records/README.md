# RE8CH DNS records for Atlantic

RE8CH signs its DNS records and Atlantic's authorities follow them.

| Setting | Value |
|---|---|
| `clusterRef` | `re8ch` |
| `url` | `https://among-clusters.service.re8ch.com/v1/authority-records` |
| `zones` | `api`, `db-ro`, `db-rw`, `service`, `functions` and `test` under `re8ch.com.` |
| Public key | [re8ch.pem](re8ch.pem) |

The private key stays in the RE8CH Secret `regional-routing/public-edge-records-signing`.

The host name must already be in Atlantic's starting copy, because Atlantic
answers for the zone it fetches from. The starting copy must also hold the
services from `public-edge-runtime`, such as `pillars.service` and `yu.service`.
