# Diagram workflow

For both the current and the proposed architecture: **build the graph, draw it with `diagram.py`, read the audit**. The
drawing is made by code (`aws_diagram.py`): AWS zone containers with the official badges, nodes with the official
service icons, orthogonal connectors, a title and a legend. No agent redraw, no screenshot inspection: the geometry is
checked by the renderer and recorded in `diagram-qa.json`.

## Current state

```bash
python3 "$REVIEW_SKILL/scripts/diagram.py" --inventory "$RUN_DIR/03-as-is-enriched/inventory.json" \
    --output "$RUN_DIR/04-review/diagrams" --name as-is --title "<workload>: current architecture" --language "$LANG"
```

One command writes `diagram-graph.json`, `as-is.aws.svg`, `as-is.aws.html`, `diagram-qa.json` and `diagram-audit.json`
(ids and coverage). Exit code 0 means drawn, audited and geometry-checked; the report is `Final` only on that audit.

The default graph has groups (region > VPC > Availability Zone > subnet, plus regional services) and places each
in-scope resource by its recorded subnet, AZ or VPC. Security groups, route tables, target groups, log groups, alarms and
rules are aggregate nodes that keep every ID; volumes join their instance. Architectural CloudFormation resources the
inventory does not list (ElastiCache, ECR, pipelines, secrets, node groups...) become nodes with `stack_resources`. Node
labels name the type and the resource ("NAT gateway shopnow-nat-a", "ECS service order-api"); the detail line carries
the class, version or placement the collector saw; edges come from the inventory's relationships.

**Edit the graph only when the drawing would otherwise mislead.** The default is complete and honest. Edit
`diagram-graph.json` when roles, ports or declared paths matter for the review: relabel nodes with their role ("order API",
"image bucket"), add the listener and target-group paths, add edges declared in templates or source as `state:
"declared"`, mark links you could not confirm `unresolved`. Keep every resource ID and every subnet/AZ/VPC group, then
redraw with `--graph FILE --inventory ...`; the helper stops when the graph leaves collected resources out. Write labels
in the run's output language; the renderer's own text (title, legend) is localized with the report.

**Completeness is enforced.** Everything collected in scope must be drawn, as its own node or inside an aggregate or
group. `diagram-audit.json` fails when any in-scope resource, subnet, AZ, VPC or architectural stack resource is
missing, and the unified report stays a draft until it passes.

A connection declared in source is not observed traffic; unverified links stay `unresolved`. Do not invent traffic
arrows or make up topology. If workload relationships remain unavailable after enrichment, say so in the title
("inventory overview") and name the missing evidence.

## How the drawing is made

- Region: the regional services in one panel on the left, grouped by purpose under small uppercase mono headings
  (compute and containers, CI/CD, data and storage, integration, security and identity, observability, AI, network),
  and the VPCs beside it. A bucket, rule, topic or log group joins the section of what it serves (an artifact bucket
  sits with CI/CD). A services group that is the whole drawing (a pipeline's stages joined by connectors) keeps its
  plain grid. VPC: the gateways, endpoints and VPC-wide aggregates (route tables, security groups) on top,
  Availability Zones as columns with their subnets stacked in aligned tiers (public first); a subnet with nothing in
  it is a short band with its title. Resources deployed across one tier of subnets (an ALB, ECS services, an EKS
  cluster over the app subnets, an Aurora cluster over its DB subnet group) are a band drawn inside those subnets,
  across the AZ columns, under the subnets' own components; other multi-subnet resources a band under the columns.
- Nodes are cards: the official service icon on the left, the name in bold beside it, then one or two short mono
  lines of configuration facts (`m5.2xlarge · us-east-1a`, `internal · HTTP:80 · no TLS listener`, `FARGATE · 2/2
  tasks · :8000`) and the short resource id. The facts come from the inventory attributes (`graph_from_inventory`);
  an edited graph keeps its own. Connectors attach to the card border and never run through another component or a
  group title.
- A single point of failure from the review is a dashed red ring around the card with a `SPOF` tag and a short red
  italic caption (`SPOF: single instance, no ASG (1a)`). diagram.py reads `findings.json` beside the output folder
  (`04-review/findings.json` for `--output 04-review/diagrams`, or `--findings FILE`) and marks the FAIL/WARN checks of
  MEDIUM severity or above of `EC2_SINGLE_INSTANCE_NO_ASG`, `AURORA_SINGLE_INSTANCE` (on the writer instance),
  `ELASTICACHE_MULTI_AZ` and `RDS_RESILIENCE` (`spof` and `spof_findings` on the node). Run `review.py` first (step 3).
- Connector tags are short uppercase mono labels on a white plate beside their line (`5432`, `SECRET`, `TARGET`; the
  full label stays in the connector's title). Solid grey: a relationship read from the configuration; dashed blue:
  declared in a template or source only.
- A header (an eyebrow with the state, account, regions and collection date, the title, a one-line subtitle) and a
  legend strip under a hairline explain every mark drawn: connector styles, card states, the SPOF ring, aggregate
  (×N) cards, external components (`external: true`, grey card), public and private subnets, bands and frames.
- Every drawing is laid out for the report's fixed 1,200 px content column and shown there at 1:1 (12 px names stay
  12 px): rows of AZ columns, VPCs and cards wrap to that width, and a services panel with a row to itself takes as many
  card columns as fit. 1,200 px fits every common desktop browser window (1,280 px and wider) without a scroll bar.
- A graph is one drawing unless it has more than 60 components or is taller than 1,800 px at that width; then it is
  drawn as views: one per VPC (the busiest first), then the services and other groups of each region ("View 2: VPC
  shop-vpc 10.70.0.0/16", "View 5: Regional services · Region us-east-1"). A connector to a component of another view
  is a chip under the component ("→ Secrets Manager · View 5"), not a line across the drawing. A graph with one VPC
  stays one drawing when more than 30% of its connectors would run between the views.
- When the scope holds two or more VPCs or any connection between networks, diagram.py adds a network overview
  (`overview` in the graph), drawn as View 1: a card per VPC (name, CIDR, AZ and subnet counts, internet and NAT
  gateways), a hub per transit gateway (its shared default route table noted), the customer gateways and Direct
  Connect links, and one connector per VPC peering, transit gateway attachment, VPN connection and Direct Connect
  virtual interface. A connector no route table of the VPC uses is dashed grey ("peering, no route"); a peer VPC in
  another account is an external card.
- The `.aws.svg` file stacks the views; the report shows one at a time, picked with chips (CSS only), and prints all.
  `diagram-qa.json` records the views.
- Grouping resources wrap what they apply to: a security group attachment is a red dashed frame around the attached
  component, a target group whose registered components sit in one zone (the services and pods registered in it, in
  either direction; the load balancer that forwards to it is no member) is a purple dashed container around them, an
  Auto Scaling group or EKS node group is an orange dashed container around its instances. The membership edges are
  drawn by the containment and keep their ids on the container; connectors to the target group end at its border.
  With `--inventory`, diagram.py writes each grouping resource's name and id into the graph (`members`, and
  `target_resources` / `source_resources` on the edges), so a frame is titled with the security group's name and short
  id (`sg-0313…8235`), and an aggregate of target groups becomes one container per target group (name, protocol and
  port) with a listener line to each target group it serves (extra lines repeat the edge id as `data-edge-repeat`).
- Style follows the aws-diagram-design skill: 1 px zone borders with 4,4 dashes, rounded bends (r 8), a small bridge
  where a less important connector (declared, then unconfirmed) crosses another, 8 x 6 arrowheads, tags 4-5 px off
  their line on a white plate, a component the proposal changes marked by its tag on a plain card (dashed outlines for
  proposed, removal candidate, declared and unconfirmed components), resource ids in mono, every value on an 8 px
  grid, and ids prefixed per drawing (`<name>-<hash>-title`, `-arrow`) so several drawings can sit in one page.
- The arrangement is searched, not fixed: column counts and member order (barycentre of the connected components) are
  tried and the arrangement with the fewest crossings, bends and the shortest connectors wins; the result is the same
  for the same graph. Names wrap at spaces first and split an over-long identifier only at - _ / without leaving a
  piece shorter than four characters. `diagram-qa.json` `readability` records connectors, crossings, bends, total and
  longest length and the drawing size.
- Zones follow the official AWS convention (region and AZ dashed teal, VPC purple, private subnet teal, public subnet
  green, badge top-left). A subnet is public when its route table (explicit, else the VPC's main table) sends
  0.0.0.0/0 to an internet gateway; with `--inventory` an edited graph is corrected the same way. Node states:
  `observed`/`retained` the plain card, `declared` dashed grey, `changed` the plain card with its tag, `proposed`
  orange dashed, `removal_candidate` red dashed, `unresolved` grey dashed; every non-observed state carries a tag and the
  legend explains it. Edge states: `observed_configuration`, `declared`, `proposed`, `unresolved`.
- Attachments to an aggregate route-table node are chips on the card ("RT"), not lines; the edge keeps its id on
  the chip.
- Icons come from the aws-diagram-design companion skill (`assets/aws-icons`, found beside this skill or in the
  client's skills folder; `--icons DIR` or `MODA_AWS_ICONS` to point elsewhere). Without it, nodes carry a coloured
  service tag; `diagram-qa.json` records which.
- `diagram-qa.json` checks: every node inside its group, no two nodes overlap, every connector ends at its nodes and
  runs through no other node, edge labels sit beside their own line where no other line crosses (otherwise a numbered
  marker explained under "Connections"), every label fits (long labels are wrapped, then shortened with "…" and listed under `notes`). A failing
  check fails the command; fix the graph (shorter labels, fewer nodes per group) rather than the drawing.
- `--d2` additionally writes the D2 source and renders it with `d2` when installed, as a structural cross-check. It is
  not needed for the deliverable.

Look at the drawing when a reader will (open `as-is.aws.html`); do not spend model turns on screenshots when the QA
passed. If something looks wrong, the fix is in the graph or in `aws_diagram.py`, not in a hand-edited SVG.

## Proposed state

Specialist SA Agents write their own focused graphs (`05-modernization/specialists/<id>/diagram-graph.json`, states
`retained`/`changed`/`proposed`/`removal_candidate`/`unresolved`) and draw them with the same command
(`--graph ... --name diagram`, no inventory: the audit checks ids only). The combined target architecture
(`05-modernization/diagrams/runtime/to-be.aws.svg`) is drawn from the merged proposed graph the same way. Mark new
proposed nodes and retained existing components explicitly; do not present proposal components as observed resources.

**Span groups.** A resource deployed in several subnets (one per AZ: ALBs, ECS services with `awsvpcConfiguration`,
Lambda in a VPC, EKS clusters) is placed in a group of kind `subnet-span` named after those subnets, with `subnet_ids`
and `availability_zones` on the group. It is drawn as a band under the AZ columns. Never label it as a VPC-level or
subnet-less resource: it is inside those subnets, in every listed AZ.

**Pods and other IP targets.** A target group of type `ip` that no ECS service owns becomes a node `Kubernetes pods
behind <target group> × N` (or `IP targets of …`) placed in the subnets its target IPs fall into (kind
`elbv2.ip-targets`, `target_group` on the node). The ECS service node already stands for the tasks registered in its
own target groups.
