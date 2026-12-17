# The label switch

Energy labels come from EP-Online (RVO). They are not openly licensed: the API key is personal,
and the terms do not allow passing label data on to third parties per dwelling. A bucket with
labels, or with a heat signature computed from a label, fetched to a participant's phone, is
such passing on. So label data is **not** published unless the operator decides the terms allow
it.

The switch is the environment variable `NFH_BUCKETS_LABEL_IN_PUBLICATION`:

| Value | What happens |
|---|---|
| unset / `false` (default) | No `label-NN.parquet` files. No label column and no signature computed with a label in any other file: the builder refuses them (`columns.check_layer`), and `openhome-databuckets verify` refuses a month that has them. The signature is AnonyMate's `passend` with the dwelling type from the building's shape only. |
| `true` | The population must have been made with EP-Online data (AnonyMate's own EP-Online ingest, with the operator's API key, on the operator's server). The builder then also writes `label-NN.parquet`: the label data and the signature computed with the label. The open files stay as they are. |

`manifest.json` states the switch (`"label_switch"`), so anyone can see what a month contains.

Never turn the switch on in the GitHub workflow of this public repository: its releases are
public. Build a label layer on a server, and serve it from there.
