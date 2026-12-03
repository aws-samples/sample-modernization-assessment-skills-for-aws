"""The AWS-styled diagram drawn by code (aws_diagram.py through diagram.py): layout, routing, ids, audit and QA."""
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import run_python  # noqa: E402
from test_platform_rules import load, res, ACCOUNT, REGION  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DIAGRAM = ROOT / "skills/aws-architecture-review/scripts/diagram.py"
AWS_DIAGRAM = ROOT / "skills/aws-architecture-review/scripts/aws_diagram.py"
diagram = sys.modules.get("diagram_platform") or load("diagram_platform", "skills/aws-architecture-review/scripts/diagram.py")
aws = load("aws_diagram_test", "skills/aws-architecture-review/scripts/aws_diagram.py")
kit = load("report_kit_for_diagram", "skills/aws-architecture-review/scripts/report_kit.py")


def sub(sid, cidr, az, name, public=False):
    return res("ec2.subnet", sid, {"SubnetId": sid, "VpcId": "vpc-1", "CidrBlock": cidr, "AvailabilityZone": az, "MapPublicIpOnLaunch": public,
                                   "Tags": [{"Key": "Name", "Value": name}]}, ["e1"])


def inventory():
    """A small VPC: two AZs with a public and a private subnet each, a NAT gateway, an ALB over both app subnets, an ECS
    service, an Aurora cluster with one writer, security groups, and a pipeline outside the VPC."""
    alb = f"arn:aws:elasticloadbalancing:{REGION}:{ACCOUNT}:loadbalancer/app/internal/1"
    return {"run_id": "20261101T000000Z", "account_id": ACCOUNT, "regions": [REGION], "services": ["ec2", "elbv2", "ecs", "rds", "codepipeline"],
            "relationships": [
                {"source": f"{ACCOUNT}:{REGION}:rds.instance:writer", "target": f"{ACCOUNT}:{REGION}:rds.cluster:orders", "relation": "member_of", "evidence_ids": ["e1"]},
                {"source": f"{ACCOUNT}:{REGION}:elbv2.load-balancer:{alb}", "target": f"{ACCOUNT}:{REGION}:ec2.security-group:sg-1", "relation": "associated_with", "evidence_ids": ["e1"]},
                {"source": f"{ACCOUNT}:{REGION}:ec2.nat-gateway:nat-1", "target": f"{ACCOUNT}:{REGION}:ec2.internet-gateway:igw-1", "relation": "routes_to", "evidence_ids": ["e1"]},
                {"source": f"{ACCOUNT}:{REGION}:codepipeline.pipeline:shop", "target": f"{ACCOUNT}:{REGION}:ecs.service:arn:svc", "relation": "deploys_to", "evidence_ids": ["e1"]}],
            "resources": [
                res("ec2.vpc", "vpc-1", {"VpcId": "vpc-1", "CidrBlock": "10.70.0.0/16", "Tags": [{"Key": "Name", "Value": "shop-vpc"}]}, ["e1"]),
                sub("subnet-pa", "10.70.0.0/24", "us-east-1a", "public-a", True), sub("subnet-pb", "10.70.1.0/24", "us-east-1b", "public-b", True),
                sub("subnet-a", "10.70.10.0/24", "us-east-1a", "app-a"), sub("subnet-b", "10.70.11.0/24", "us-east-1b", "app-b"),
                res("ec2.nat-gateway", "nat-1", {"NatGatewayId": "nat-1", "SubnetId": "subnet-pa", "VpcId": "vpc-1"}, ["e1"], name="nat-a"),
                res("ec2.internet-gateway", "igw-1", {"InternetGatewayId": "igw-1", "Attachments": [{"VpcId": "vpc-1"}]}, ["e1"], name="igw"),
                res("ec2.security-group", "sg-1", {"GroupId": "sg-1", "VpcId": "vpc-1", "IpPermissions": []}, ["e1"], name="alb-sg"),
                res("ec2.security-group", "sg-2", {"GroupId": "sg-2", "VpcId": "vpc-1", "IpPermissions": []}, ["e1"], name="app-sg"),
                res("elbv2.load-balancer", alb, {"LoadBalancerName": "internal", "Scheme": "internal", "Type": "application", "VpcId": "vpc-1",
                                                 "AvailabilityZones": [{"SubnetId": "subnet-a", "ZoneName": "us-east-1a"}, {"SubnetId": "subnet-b", "ZoneName": "us-east-1b"}]}, ["e1"], name="internal"),
                res("ecs.service", "arn:svc", {"serviceName": "catalog-api", "launchType": "FARGATE", "desiredCount": 2,
                                               "networkConfiguration": {"awsvpcConfiguration": {"subnets": ["subnet-a", "subnet-b"]}}}, ["e1"], name="catalog-api"),
                res("rds.cluster", "orders", {"DBClusterIdentifier": "orders", "Engine": "aurora-postgresql", "DBClusterMembers": [{"DBInstanceIdentifier": "writer"}]}, ["e1"], name="orders"),
                res("rds.instance", "writer", {"DBInstanceIdentifier": "writer", "DBInstanceClass": "db.r6g.large", "AvailabilityZone": "us-east-1b",
                                              "DBSubnetGroup": {"VpcId": "vpc-1", "Subnets": [{"SubnetIdentifier": "subnet-a"}, {"SubnetIdentifier": "subnet-b"}]}}, ["e1"], name="writer"),
                res("codepipeline.pipeline", "shop", {"name": "shop"}, ["e1"], name="shop")]}


def ids_in(svg, kind):
    return set(re.findall(rf'data-{kind}-id="([^"]+)"', svg))


def network_inventory():
    """Three VPCs: shop (two AZs) peered with data (routes on one side only), shop and ops attached to a transit gateway
    whose default route table is shared, a VPN from the transit gateway to a customer gateway, and a peering to a VPC
    in another account; a Web ACL of no region (CloudFront scope)."""
    def vpc(vid, cidr, name):
        return res("ec2.vpc", vid, {"VpcId": vid, "CidrBlock": cidr, "Tags": [{"Key": "Name", "Value": name}]}, ["e1"])
    def subnet(sid, vid, cidr, az):
        return res("ec2.subnet", sid, {"SubnetId": sid, "VpcId": vid, "CidrBlock": cidr, "AvailabilityZone": az, "Tags": [{"Key": "Name", "Value": sid}]}, ["e1"])
    def table(rid, vid, subnets, routes):
        return res("ec2.route-table", rid, {"RouteTableId": rid, "VpcId": vid, "Associations": [{"SubnetId": x} for x in subnets],
                                            "Routes": [{"DestinationCidrBlock": "10.0.0.0/8", "GatewayId": "local", "State": "active"}] + routes}, ["e1"])
    resources = [vpc("vpc-1", "10.70.0.0/16", "shop-vpc"), vpc("vpc-2", "10.80.0.0/16", "data-vpc"), vpc("vpc-3", "10.90.0.0/16", "ops-vpc"),
                 subnet("subnet-1a", "vpc-1", "10.70.0.0/24", "us-east-1a"), subnet("subnet-1b", "vpc-1", "10.70.1.0/24", "us-east-1b"),
                 subnet("subnet-2a", "vpc-2", "10.80.0.0/24", "us-east-1a"), subnet("subnet-3a", "vpc-3", "10.90.0.0/24", "us-east-1a"),
                 table("rtb-1", "vpc-1", ["subnet-1a", "subnet-1b"], [{"DestinationCidrBlock": "10.80.0.0/16", "VpcPeeringConnectionId": "pcx-1", "State": "active"},
                                                                       {"DestinationCidrBlock": "10.0.0.0/8", "TransitGatewayId": "tgw-1", "State": "active"}]),
                 table("rtb-2", "vpc-2", ["subnet-2a"], []), table("rtb-3", "vpc-3", ["subnet-3a"], []),
                 res("ec2.vpc-peering", "pcx-1", {"Status": {"Code": "active"}, "RequesterVpcInfo": {"VpcId": "vpc-1", "OwnerId": ACCOUNT},
                                                  "AccepterVpcInfo": {"VpcId": "vpc-2", "OwnerId": ACCOUNT}}, ["e1"]),
                 res("ec2.vpc-peering", "pcx-2", {"Status": {"Code": "active"}, "RequesterVpcInfo": {"VpcId": "vpc-3", "OwnerId": ACCOUNT},
                                                  "AccepterVpcInfo": {"VpcId": "vpc-9", "OwnerId": "999999999999", "CidrBlock": "172.16.0.0/16"}}, ["e1"]),
                 res("ec2.transit-gateway", "tgw-1", {"Options": {"AmazonSideAsn": 64512, "DefaultRouteTableAssociation": "enable",
                                                               "DefaultRouteTablePropagation": "enable"}, "Tags": [{"Key": "Name", "Value": "core"}]}, ["e1"]),
                 res("ec2.transit-gateway-attachment", "tgw-attach-1", {"TransitGatewayId": "tgw-1", "ResourceType": "vpc", "ResourceId": "vpc-1", "State": "available"}, ["e1"]),
                 res("ec2.transit-gateway-attachment", "tgw-attach-3", {"TransitGatewayId": "tgw-1", "ResourceType": "vpc", "ResourceId": "vpc-3", "State": "available"}, ["e1"]),
                 res("ec2.transit-gateway-attachment", "tgw-attach-v", {"TransitGatewayId": "tgw-1", "ResourceType": "vpn", "ResourceId": "vpn-1", "State": "available"}, ["e1"]),
                 res("ec2.customer-gateway", "cgw-1", {"IpAddress": "198.51.100.7", "BgpAsn": "65000", "Tags": [{"Key": "Name", "Value": "office"}]}, ["e1"]),
                 res("ec2.vpn-connection", "vpn-1", {"CustomerGatewayId": "cgw-1", "TransitGatewayId": "tgw-1", "State": "available",
                                                     "VgwTelemetry": [{"Status": "UP"}, {"Status": "DOWN"}]}, ["e1"]),
                 res("directconnect.connection", "dxcon-1", {"connectionName": "dc1", "location": "EqDC2", "bandwidth": "1Gbps", "connectionState": "available"}, ["e1"]),
                 res("directconnect.gateway", "dxgw-1", {"directConnectGatewayName": "corp", "amazonSideAsn": 64600}, ["e1"]),
                 res("directconnect.virtual-interface", "dxvif-1", {"connectionId": "dxcon-1", "directConnectGatewayId": "dxgw-1",
                                                                  "virtualInterfaceType": "transit", "virtualInterfaceState": "available"}, ["e1"]),
                 res("ec2.transit-gateway-attachment", "tgw-attach-d", {"TransitGatewayId": "tgw-1", "ResourceType": "direct-connect-gateway",
                                                                         "ResourceId": "dxgw-1", "State": "available"}, ["e1"]),
                 res("wafv2.web-acl", "acl-edge", {"Name": "edge"}, ["e1"], region="global")]
    return {"run_id": "20261101T000000Z", "account_id": ACCOUNT, "regions": [REGION], "services": ["ec2"], "relationships": [], "resources": resources}


class AwsDiagramTests(unittest.TestCase):
    def test_diagram_py_draws_audits_and_checks_geometry_without_an_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory.json").write_text(json.dumps(inventory()))
            run = run_python(str(DIAGRAM), "--inventory", str(root / "inventory.json"), "--output", str(root / "diagrams"), "--name", "as-is",
                             "--title", "shop: current architecture", "--icons", str(root / "no-icons-here"), capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
            out = json.loads(run.stdout)
            self.assertEqual((out["status"], out["coverage"], out["audit"], out["geometry"]), ("drawn", "pass", "pass", "pass"))
            self.assertEqual(out["icons"], "service_tags", "without the companion skill, nodes carry a service tag instead of an icon")
            for name in ("as-is.aws.svg", "as-is.aws.html", "diagram-graph.json", "diagram-qa.json", "diagram-audit.json"):
                self.assertTrue((root / "diagrams" / name).is_file(), name)
            self.assertFalse((root / "diagrams/as-is.d2").exists(), "D2 is opt-in now")
            graph = json.loads((root / "diagrams/diagram-graph.json").read_text())
            svg = (root / "diagrams/as-is.aws.svg").read_text()
            kit.scan_svg(svg)  # embeddable: no scripts, no external references
            self.assertEqual(ids_in(svg, "node"), {n["id"] for n in graph["nodes"]})
            self.assertEqual(ids_in(svg, "group"), {g["id"] for g in graph["groups"]})
            self.assertEqual(ids_in(svg, "edge"), {e["id"] for e in graph["edges"]}, "badge edges keep their id on the chip")
            self.assertIn('data-kind="public-subnet"', svg); self.assertIn('data-kind="subnet"', svg)
            self.assertIn("Public subnet public-a", svg); self.assertIn("Private subnet app-a", svg)
            self.assertIn("NAT gateway nat-a", svg); self.assertIn("ECS service catalog-api", svg)
            self.assertIn(">LEGEND<", svg); self.assertIn("shop: current architecture", svg)
            self.assertIn(">alb-sg<", svg, "diagram.py names the security group of the ALB frame from the inventory")
            sg_edge = next(e for e in json.loads((root / "diagrams/diagram-graph.json").read_text())["edges"] if e["label"] == "associated with")
            self.assertEqual(sg_edge.get("target_resources"), [f"{ACCOUNT}:{REGION}:ec2.security-group:sg-1"])
            self.assertNotIn("<script", svg.lower())
            qa = json.loads((root / "diagrams/diagram-qa.json").read_text())
            self.assertEqual(qa["status"], "pass")
            for check in ("nodes_inside_their_group", "no_node_overlap", "edges_end_at_their_nodes", "connectors_avoid_nodes"):
                self.assertEqual(qa["checks"][check]["status"], "pass", check)
            self.assertEqual(qa["size"]["badge_edges"], 1, "the ALB -> security group attachment is a chip, not a line")
            audit = json.loads((root / "diagrams/diagram-audit.json").read_text())
            self.assertEqual((audit["status"], audit["coverage"]["status"], audit["geometry"]["status"]), ("pass", "pass", "pass"))
            self.assertIn("geometry checked", audit["visual_inspection"])
            # connectors are orthogonal
            for d in re.findall(r'<g data-edge-id="[^"]+"><path d="([^"]+)"', svg):
                pts = [tuple(map(float, p.split())) for p in d[2:].split(" L ")]
                for a, b in zip(pts, pts[1:]):
                    self.assertTrue(abs(a[0] - b[0]) < 0.6 or abs(a[1] - b[1]) < 0.6, f"diagonal segment in {d[:60]}")
            # the audit command still works on the drawing, as before
            check = run_python(str(DIAGRAM), "--audit-graph", str(root / "diagrams/diagram-graph.json"), "--audit-svg", str(root / "diagrams/as-is.aws.svg"),
                               "--inventory", str(root / "inventory.json"), "--output", str(root / "audit"), capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stderr)

    def test_a_subnet_is_public_when_its_route_table_reaches_an_internet_gateway(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("diagram_public", ROOT / "skills/aws-architecture-review/scripts/diagram.py")
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        def subnet(sid, name, map_public=False):
            return {"id": f"a:r:ec2.subnet:{sid}", "type": "ec2.subnet", "native_id": sid, "region": "us-east-1",
                    "attributes": {"VpcId": "vpc-1", "AvailabilityZone": "us-east-1a", "CidrBlock": "10.0.0.0/24", "MapPublicIpOnLaunch": map_public,
                                   "Tags": [{"Key": "Name", "Value": name}]}}
        def table(tid, routes, assoc):
            return {"id": f"a:r:ec2.route-table:{tid}", "type": "ec2.route-table", "native_id": tid, "region": "us-east-1",
                    "attributes": {"VpcId": "vpc-1", "Routes": routes, "Associations": assoc}}
        igw = [{"DestinationCidrBlock": "0.0.0.0/0", "GatewayId": "igw-1", "State": "active"}]
        nat = [{"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": "nat-1", "State": "active"}]
        inventory = {"resources": [subnet("subnet-pub", "nat-subnet"), subnet("subnet-app", "app", map_public=True), subnet("subnet-main", "other"),
                                   table("rtb-pub", igw, [{"SubnetId": "subnet-pub"}]), table("rtb-app", nat, [{"SubnetId": "subnet-app"}]),
                                   table("rtb-main", igw, [{"Main": True}])]}
        public, known = module.public_subnets(inventory)
        self.assertTrue(known)
        self.assertEqual(public, {"subnet-pub", "subnet-main"},
                         "a NAT subnet with MapPublicIpOnLaunch off is public; a subnet routed to NAT is private; the main table covers the rest")
        self.assertEqual(module.public_subnets({"resources": [subnet("subnet-x", "x", map_public=True)]}), (set(), False),
                         "without route tables the caller falls back to MapPublicIpOnLaunch")

    def test_every_icon_mapping_points_at_a_file_of_the_icon_set(self):
        roots = aws.icon_roots()
        if not roots:
            self.skipTest("aws-diagram-design icons not installed beside the skill or in a client skills folder")
        missing = {k: v[0] for k, v in aws.ICONS.items() if v[0] and not (roots[0] / v[0]).is_file()}
        self.assertEqual(missing, {})
        for service in ("codebuild", "secretsmanager", "sns", "logs", "iam", "cloudwatch"):
            self.assertIsNotNone(aws.icon_for({"service": service})[0], service)

    def test_labels_never_cover_nodes_titles_or_each_other_and_wide_rows_wrap(self):
        """Field case: edge labels sat on group titles, under nodes and on top of each other, and a six-stage DevOps
        view drew 3,600 px wide. Labels now go where nothing else is, or become numbered markers explained under the
        legend, and a row of groups wraps at MAX_ROW_W."""
        groups = [{"id": "region", "label": "Region us-east-1", "kind": "region", "parent": None, "resource_ids": []}]
        nodes, edges = [], []
        for g in range(6):
            groups.append({"id": f"stage{g}", "label": f"Stage {g} with a fairly long title", "kind": "other", "parent": "region", "resource_ids": []})
            for k in range(3):
                nodes.append({"id": f"n{g}{k}", "label": f"Component {g}.{k} with a long name", "detail": "detail text that wraps over two lines",
                              "service": "ecs", "type": "ecs.service", "group": f"stage{g}", "state": "observed", "resource_ids": []})
        for g in range(5):
            for k in range(3):
                edges.append({"id": f"e{g}{k}", "source": f"n{g}{k}", "target": f"n{g + 1}{(k + 1) % 3}", "label": f"connection {g}.{k} carries a long description", "state": "observed_configuration"})
        graph = {"title": "Wide pipeline", "groups": groups, "nodes": nodes, "edges": edges}
        with tempfile.TemporaryDirectory() as tmp:
            qa = aws.render(graph, Path(tmp), "wide", None, None, None)
            self.assertEqual(qa["checks"]["labels_clear"]["status"], "pass", qa["checks"]["labels_clear"])
            self.assertEqual(qa["checks"]["readable_width"]["status"], "pass", qa["size"])
            self.assertLessEqual(qa["size"]["width"], aws.MAX_ROW_W + 2 * aws.MARGIN + 2 * aws.PAD)
            svg = (Path(tmp) / "wide.aws.svg").read_text()
            placed = svg.count('data-label-for="')
            self.assertEqual(placed, len(edges), "every edge label is drawn, inline or as a numbered marker")
            for number in qa["checks"]["labels_clear"]["numbered"]:
                self.assertIn(f">{number}</text>", svg)
            if qa["checks"]["labels_clear"]["numbered"]:
                self.assertIn(">CONNECTIONS<", svg)

    def test_many_vpcs_get_a_network_overview_and_one_page_wide_view_each(self):
        """Field case: an account-wide scope with eight VPCs was one 11,840 px drawing, unreadable in the report, and
        peering and the transit gateway were cards with no connectors. Every view is now laid out for the report's
        fixed 1,200 px column: a network overview (a card per VPC, the transit gateway hub, the customer gateway, one
        connector per peering, attachment and VPN, dashed when no route table uses it), then one view per VPC and one
        for the services. The report shows one view at a time, picked with chips."""
        inv = network_inventory()
        graph = diagram.graph_from_inventory(inv)
        diagram.validate_graph(graph)
        self.assertIn("services-global", {g["id"] for g in graph["groups"]}, "a resource of no region goes to Global services (it crashed the builder)")
        ov = graph["overview"]
        cards = {n["id"]: n for n in ov["nodes"]}
        self.assertEqual(set(cards), {"ov-vpc-1", "ov-vpc-2", "ov-vpc-3", "ov-vpc-9", "ov-tgw-1", "ov-cgw-1", "ov-dxcon-1", "ov-dxgw-1"})
        self.assertTrue(cards["ov-vpc-9"].get("external"), "a peer in another account is an external card")
        self.assertIn("10.70.0.0/16 · 2 AZ · 2 subnets", cards["ov-vpc-1"]["detail"])
        self.assertIn("default route table shared", cards["ov-tgw-1"]["detail"])
        links = {(e["source"], e["target"]): (e["label"], e["state"]) for e in ov["edges"]}
        self.assertEqual(links[("ov-vpc-1", "ov-vpc-2")], ("peering, one-way routes", "observed_configuration"))
        self.assertEqual(links[("ov-vpc-3", "ov-vpc-9")], ("peering, no route", "no_route"))
        self.assertEqual(links[("ov-vpc-1", "ov-tgw-1")], ("attachment", "observed_configuration"))
        self.assertEqual(links[("ov-vpc-3", "ov-tgw-1")], ("attachment, no route", "no_route"))
        self.assertEqual(links[("ov-tgw-1", "ov-cgw-1")], ("VPN 1/2 tunnels up", "observed_configuration"))
        self.assertEqual(links[("ov-dxcon-1", "ov-dxgw-1")], ("transit VIF", "observed_configuration"), "Direct Connect: connection, VIF, gateway")
        self.assertEqual(links[("ov-dxgw-1", "ov-tgw-1")], ("DX attachment", "observed_configuration"))
        self.assertNotIn("tgw-attach-v", {rid.rsplit(":", 1)[-1] for n in graph["nodes"] if n["type"] == "ec2.transit-gateway-attachment" for rid in n["resource_ids"]},
                         "a VPN attachment is on the hub's card, not a card of its own")
        with tempfile.TemporaryDirectory() as tmp:
            qa = aws.render(graph, Path(tmp), "net", None, None, None)
            self.assertEqual(qa["status"], "pass", qa["checks"])
            self.assertEqual(qa["checks"]["views"]["headings"], ["View 1: Network overview", "View 2: Architecture"], "a small graph: the overview and one drawing")
        # many components: one view per VPC (the busiest first) and one for the services
        for k in range(66):
            vid, sid = (("vpc-1", "subnet-1a"), ("vpc-1", "subnet-1b"), ("vpc-2", "subnet-2a"))[k % 3]
            inv["resources"].append(res("ec2.instance", f"i-{k:04d}", {"InstanceId": f"i-{k:04d}", "SubnetId": sid, "VpcId": vid, "InstanceType": "t3.small"}, ["e1"]))
        graph = diagram.graph_from_inventory(inv)
        with tempfile.TemporaryDirectory() as tmp:
            qa = aws.render(graph, Path(tmp), "net", None, None, None)
            svg = (Path(tmp) / "net.aws.svg").read_text()
            self.assertEqual(qa["status"], "pass", qa["checks"])
            self.assertEqual(qa["checks"]["views"]["headings"], ["View 1: Network overview", "View 2: VPC shop-vpc 10.70.0.0/16", "View 3: VPC data-vpc 10.80.0.0/16",
                                                                 "View 4: VPC ops-vpc 10.90.0.0/16", "View 5: Regional services · Region us-east-1 · Global services"])
            pages = re.findall(r"<!--view:(\d+)--><svg x=\"0\" y=\"\d+\" xmlns=\"[^\"]+\" width=\"(\d+)\"", svg)
            self.assertEqual(pages, [(str(k), str(aws.PAGE_W)) for k in range(1, 6)], "every view is exactly the report's column wide")
            self.assertEqual(qa["checks"]["readable_width"]["status"], "pass")
            self.assertIn('data-overview-node-id="ov-tgw-1"', svg, "the overview's cards are not counted as graph components")
            self.assertEqual(diagram.audit(graph, Path(tmp) / "net.aws.svg", require_coverage=False)["status"], "pass")
            self.assertIn('stroke-dasharray="6,4"', svg, "a connection no route table uses is dashed")
            block = kit.diagram_views(svg, "zoom-as-is", lambda part: f'<a class="zoom-open" href="#zoom-as-is">{part}</a>')
            self.assertEqual(block.count('type="radio"'), 5); self.assertEqual(block.count('<div class="dg-view">'), 5)
            self.assertEqual(block.count(" checked"), 1, "the overview shows first")
            self.assertIn('<label for="zoom-as-is-2"><b>2</b>VPC shop-vpc 10.70.0.0/16</label>', block)
            self.assertIn("#zoom-as-is-3:checked~.dg-view:nth-of-type(3){display:block}", block)
            for part in re.findall(r'<div class="dg-view"><a [^>]*>(.*?)</a></div>', block, re.S):
                self.assertTrue(part.startswith("<svg xmlns=")); kit.scan_svg(part)
            self.assertTrue(block.endswith("<!--/dg-views-->"))
        single = '<svg xmlns="http://www.w3.org/2000/svg" data-views="1"></svg>'
        self.assertEqual(kit.diagram_views(single, "x", lambda part: f"<a>{part}</a>"), f"<a>{single}</a>", "one view: the drawing as it is")

    def test_card_nodes_and_crowded_graphs_drawn_as_views(self):
        """Field case: the centred 48 px icons with the name under them wasted space and needed two views for a typical
        workload. Nodes are now cards (icon on the left, bold name beside it, mono facts under it), connectors end on
        the card border and never run through another component, and only a graph too large for one readable drawing
        (more than SPLIT_NODES components, or beyond SPLIT_W x SPLIT_H) is cut into views along its top-level groups."""
        groups = [{"id": "region", "label": "Region us-east-1", "kind": "region", "resource_ids": []},
                  {"id": "vpc", "label": "VPC shop", "kind": "vpc", "parent": "region", "resource_ids": []},
                  {"id": "svc", "label": "Regional services", "kind": "services", "parent": "region", "resource_ids": []}]
        half = aws.SPLIT_NODES // 2 + 6
        nodes = [{"id": f"v{k}", "label": f"ECS service {k}", "type": "ecs.service", "group": "vpc", "state": "observed", "resource_ids": []} for k in range(half)]
        nodes += [{"id": f"s{k}", "label": f"Pipeline {k}", "type": "codepipeline.pipeline", "group": "svc", "state": "proposed" if k == 0 else "observed", "resource_ids": []}
                  for k in range(half)]
        edges = [{"id": f"in{k}", "source": f"v{k}", "target": f"v{k + 1}", "label": "calls", "state": "observed_configuration"} for k in range(0, 12, 2)]
        edges += [{"id": f"sv{k}", "source": f"s{k}", "target": f"s{k + 1}", "label": "triggers", "state": "observed_configuration"} for k in range(0, 12, 2)]
        edges += [{"id": "deploy", "source": "s0", "target": "v0", "label": "deploys", "state": "proposed"}]
        graph = {"title": "Crowded", "groups": groups, "nodes": nodes, "edges": edges}
        with tempfile.TemporaryDirectory() as tmp:
            qa = aws.render(graph, Path(tmp), "crowded", None, None, None)
            svg = (Path(tmp) / "crowded.aws.svg").read_text()
            self.assertEqual(qa["status"], "pass", qa["checks"])
            self.assertEqual((qa["size"]["views"], qa["checks"]["views"]["count"]), (2, 2))
            self.assertIn('data-views="2"', svg); self.assertIn("View 1: VPC shop", svg); self.assertIn("View 2: Regional services", svg)
            self.assertEqual(re.findall(r'data-node-id="([^"]+)"', svg).count("v0"), 1, "each component is drawn in full once")
            self.assertEqual(ids_in(svg, "node"), {n["id"] for n in nodes})
            self.assertEqual(ids_in(svg, "edge"), {e["id"] for e in edges})
            # a connector to a component of the other view is a chip under the component, not a line across the drawing
            self.assertNotIn("data-stub-of", svg); self.assertNotIn("In other views", svg)
            self.assertEqual(sorted(re.findall(r'data-edge-(?:id|repeat)="deploy" data-view-link="(\d)"', svg)), ["1", "2"], "one chip in each view")
            self.assertEqual(diagram.audit(graph, Path(tmp) / "crowded.aws.svg", require_coverage=False)["status"], "pass",
                             "every graph id appears once; the region and the second chip repeat as data-*-repeat")
            self.assertIn('data-group-repeat="region"', svg); self.assertIn('data-edge-repeat="deploy"', svg)
            self.assertEqual(qa["checks"]["connectors_clear_of_nodes"]["status"], "pass")
            plain = re.search(r'<g data-node-id="v3" data-state="observed"><title>[^<]*</title>(<[^>]+>)', svg).group(1)
            self.assertIn(f'stroke="{aws.CARD_LINE}"', plain, "an observed component is a plain card with a light outline")
            self.assertNotIn("stroke-dasharray", plain)
            self.assertRegex(svg, r'<g data-node-id="s0" data-state="proposed"><title>[^<]*</title><rect [^>]*stroke-dasharray', "a proposed one keeps its dashed outline")
            card = re.search(r'<g data-node-id="v3" data-state="observed"><title>[^<]*</title><rect x="([\d.]+)"', svg)
            name = re.search(r'<text x="([\d.]+)" y="[\d.]+" font-size="12" font-weight="600" fill="#232F3E">ECS service 3<', svg)
            self.assertIsNotNone(name, "the name is left-aligned beside the icon")
            self.assertAlmostEqual(float(name.group(1)) - float(card.group(1)), aws.TEXT_X, delta=0.2)
        # connectors end on the card border
        pair = {"groups": [], "nodes": [dict(nodes[0], group=None), dict(nodes[1], group=None)], "edges": [edges[0]]}
        boxes = aws.Layout(pair).run()
        (start, *_, end), _ = aws.route_edges(pair, boxes, set())["in0"]
        sx, sy, sw, sh = boxes["v0"]; tx, ty, tw, th = boxes["v1"]
        self.assertEqual((round(start[0], 1), round(end[0], 1)), (round(sx + sw, 1), round(tx, 1)))
        self.assertTrue(sy <= start[1] <= sy + sh and ty <= end[1] <= ty + th)
        # a graph that fits one drawing stays one drawing, even with more components than the old 24-node limit
        small = {"title": "Small", "groups": groups, "nodes": nodes[:14] + nodes[half:half + 14], "edges": [e for e in edges if e["id"] in {"in0", "in2", "sv0", "deploy"}]}
        with tempfile.TemporaryDirectory() as tmp:
            qa = aws.render(small, Path(tmp), "small", None, None, None)
            self.assertEqual(qa["size"]["views"], 1)
            self.assertEqual(qa["status"], "pass", qa["checks"])
            self.assertNotIn("data-stub-of", (Path(tmp) / "small.aws.svg").read_text())
        # members of a group are ordered along their connectors, so a chain sits side by side
        self.assertEqual(aws.flow_order(["c", "b", "a", "z"], [{"source": "a", "target": "b"}, {"source": "b", "target": "c"}]), ["a", "b", "c", "z"])

    def test_grouping_resources_wrap_what_they_apply_to(self):
        """Field request: security groups, target groups and Auto Scaling groups are drawn around the components they apply
        to (a red dashed frame, a purple container, an orange container), not as separate icons joined by lines. The ids
        stay once in the SVG, so the audit passes; the readability record and the wrap rule are part of the QA."""
        g = {"title": "T", "groups": [{"id": "vpc", "label": "VPC v", "kind": "vpc"}, {"id": "sub", "label": "Private subnet app", "kind": "subnet", "parent": "vpc"}],
             "nodes": [{"id": "alb", "label": "ALB internal", "type": "elbv2.load-balancer", "group": "sub"},
                       {"id": "svc", "label": "ECS service api", "type": "ecs.service", "group": "sub"},
                       {"id": "svc2", "label": "ECS service web", "type": "ecs.service", "group": "sub"},
                       {"id": "tg", "label": "Target group api", "type": "elbv2.target-group", "group": "sub"},
                       {"id": "sg", "label": "Security group app-sg", "type": "ec2.security-group", "group": "vpc", "resource_ids": ["x"]},
                       {"id": "asg", "label": "Auto Scaling group web", "type": "autoscaling.group", "group": "sub"},
                       {"id": "i1", "label": "EC2 web 1", "type": "ec2.instance", "group": "sub"}, {"id": "i2", "label": "EC2 web 2", "type": "ec2.instance", "group": "sub"}],
             "edges": [{"id": "e1", "source": "alb", "target": "tg", "label": "listener"}, {"id": "e2", "source": "tg", "target": "svc", "label": "registered"},
                       {"id": "e2b", "source": "tg", "target": "svc2", "label": "registered"},
                       {"id": "e3", "source": "svc", "target": "sg", "label": "Security group attachment", "drawn_as": "badge"},
                       {"id": "e4", "source": "asg", "target": "i1", "label": "member"}, {"id": "e5", "source": "asg", "target": "i2", "label": "member"}]}
        with tempfile.TemporaryDirectory() as tmp:
            qa = aws.render(g, Path(tmp), "wrap", None, None, None)
            svg = (Path(tmp) / "wrap.aws.svg").read_text()
            self.assertEqual(qa["status"], "pass", qa["checks"])
            kinds = dict((k, v) for v, k in re.findall(r'<g (data-[a-z-]+="[^"]+")[^>]*data-kind="(security-group|target-group|autoscaling)"', svg))
            self.assertEqual(kinds, {"target-group": 'data-node-id="tg"', "autoscaling": 'data-node-id="asg"', "security-group": 'data-frame-for="svc"'})
            self.assertEqual(diagram.audit(g, Path(tmp) / "wrap.aws.svg", require_coverage=False)["status"], "pass")
            self.assertEqual(ids_in(svg, "edge"), {"e1", "e2", "e2b", "e3", "e4", "e5"}, "membership edges keep their ids on the container")
            self.assertEqual(svg.count('data-edge-id="e2"'), 1)
            r = qa["readability"]
            for key in ("connectors", "crossings", "bends", "length", "longest_share_of_diagonal", "width", "height"):
                self.assertIn(key, r)
            self.assertEqual((r["connectors"], r["crossings"]), (1, 0), "only the listener is a line; registration and membership are containment")
        # wrapping breaks at spaces first and splits an over-long word only at - _ / without leaving a short piece
        self.assertEqual(aws.wrap("NAT gateway shopnow-nat-a", aws.LABEL_SIZE, 120, 3)[0], ["NAT gateway", "shopnow-nat-a"])
        lines, _ = aws.wrap("shopnow-data-dbcluster-a7sa5hydmrzh", aws.LABEL_SIZE, 90, 4)
        self.assertTrue(len(lines) > 1 and all(len(line) >= aws.MIN_PIECE for line in lines), lines)
        # the same graph twice gives the same drawing (the arrangement search is deterministic)
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            aws.render(g, Path(a), "x", None, None, None); aws.render(g, Path(b), "x", None, None, None)
            self.assertEqual((Path(a) / "x.aws.svg").read_text(), (Path(b) / "x.aws.svg").read_text())

    def test_frames_and_containers_name_their_resource_and_style_follows_the_design_skill(self):
        """Field request: frames and containers show the resource id briefly. A security group frame carries the group's
        name and short id; an aggregate of target groups becomes one container per target group (name and port) when
        each member belongs to one, and a listener to two target groups draws a line to each (the second repeats the edge
        id). Style from aws-diagram-design: ids prefixed per drawing, crossings bridged, changed components tagged
        without an outline, resource ids in mono."""
        tg = lambda name, port: {"id": f"tg-{name}", "native_id": f"arn:tg/{name}", "name": name, "detail": f"HTTP:{port} · ip"}  # noqa: E731
        g = {"title": "Named", "groups": [{"id": "vpc", "label": "VPC v", "kind": "vpc"}, {"id": "sub", "label": "Private subnet app", "kind": "subnet", "parent": "vpc"}],
             "nodes": [{"id": "alb", "label": "ALB internal", "type": "elbv2.load-balancer", "group": "sub"},
                       {"id": "a", "label": "ECS service catalog", "type": "ecs.service", "group": "sub", "state": "changed"},
                       {"id": "b", "label": "ECS service order", "type": "ecs.service", "group": "sub"},
                       {"id": "vm", "label": "EC2 chatbot", "detail": "t3.large · i-07b4811fdf0b209bf", "type": "ec2.instance", "group": "sub"},
                       {"id": "tgs", "label": "Target groups × 2", "type": "elbv2.target-group", "group": "vpc", "resource_ids": ["tg-catalog", "tg-order"],
                        "members": [tg("catalog", 8000), tg("order", 3000)]},
                       {"id": "sgs", "label": "Security groups × 1", "type": "ec2.security-group", "group": "vpc", "resource_ids": ["sg-a"],
                        "members": [{"id": "sg-a", "native_id": "sg-0313f6fd483968235", "name": "shopnow-ecs-TaskSg", "detail": ""}]}],
             "edges": [{"id": "lst", "source": "alb", "target": "tgs", "label": "listener", "target_resources": ["tg-catalog", "tg-order"]},
                       {"id": "r1", "source": "tgs", "target": "a", "label": "registered", "source_resources": ["tg-catalog"]},
                       {"id": "r2", "source": "tgs", "target": "b", "label": "registered", "source_resources": ["tg-order"]},
                       {"id": "att", "source": "vm", "target": "sgs", "label": "Security group attachment", "drawn_as": "badge", "target_resources": ["sg-a"]}]}
        with tempfile.TemporaryDirectory() as tmp:
            qa = aws.render(g, Path(tmp), "named", None, None, None)
            svg = (Path(tmp) / "named.aws.svg").read_text()
            self.assertEqual(qa["status"], "pass", qa["checks"])
            self.assertEqual(diagram.audit(g, Path(tmp) / "named.aws.svg", require_coverage=False)["status"], "pass")
            self.assertEqual(svg.count('data-kind="target-group"'), 2, "one container per target group")
            self.assertIn(">catalog<", svg); self.assertIn(">HTTP:8000 · ip<", svg); self.assertIn(">order<", svg)
            self.assertEqual(svg.count('data-edge-repeat="lst"'), 1, "the listener reaches both target groups; the second line repeats its id")
            self.assertIn(">shopnow-ecs-TaskSg<", svg); self.assertIn(">sg-0313…8235<", svg)
            self.assertIn(">i-07b4…09bf<", svg, "the instance id moves to a short mono line")
            self.assertNotRegex(svg, r'<g data-node-id="a" data-state="changed"><title>[^<]*</title><rect [^>]*fill="none"', "a changed component has its tag, no outline")
            self.assertRegex(svg, r'<g data-node-id="a" data-state="changed">.*?>changed</text>')
            self.assertIn("listener: ALB internal → catalog HTTP:8000 · ip", svg, "a line to a container names the target group")
            self.assertNotIn('id="dg-title"', svg)
            self.assertRegex(svg, r'aria-labelledby="named-[0-9a-f]{6}-title named-[0-9a-f]{6}-desc"')
            self.assertNotIn('url(#arrow)', svg)
        self.assertEqual(aws.short_id("sg-0313f6fd483968235"), "sg-0313…8235")
        # subnets keep public-first, then address order in every language (a translated label used to sort DB before app)
        app, db = {"label": "\ud504\ub77c\uc774\ube57 \uc571 10.70.10.0/24"}, {"label": "\ud504\ub77c\uc774\ube57 DB 10.70.20.0/24"}
        self.assertLess(aws.subnet_order(app), aws.subnet_order(db))
        self.assertLess(aws.subnet_order({"label": "Public 10.70.99.0/24", "public": True}), aws.subnet_order(app))
        translated = aws.translated_graph({"groups": [{"id": "s", "kind": "subnet", "label": "Public subnet web"}], "nodes": [], "edges": []}, lambda t: "\ud37c\ube14\ub9ad")
        self.assertTrue(aws.is_public_subnet(translated["groups"][0]), "a translated label keeps the public flag")
        self.assertEqual(aws.short_id("vpc-1"), "vpc-1")
        # a crossing makes the less important connector hop
        path = aws.points_to_path([(0, 50), (100, 50)], hops={0: [50]})
        self.assertIn(f"A {aws.HOP} {aws.HOP} 0 0 1", path)
        routes = {"solid": ([(50, 0), (50, 100)], None), "dashed": ([(0, 50), (100, 50)], None)}
        graph = {"edges": [{"id": "solid", "state": "observed_configuration"}, {"id": "dashed", "state": "declared"}]}
        self.assertEqual(aws.crossing_hops(graph, routes, []), {"dashed": {0: [50]}})

    def test_focused_to_be_graph_draws_states_without_an_inventory(self):
        """A specialist's drawing: retained, changed, proposed and removal-candidate nodes, a proposed edge, no inventory
        to cover. The drawing passes the id audit and tags every non-observed state."""
        graph = {"title": "Data tier with the proposed reader", "groups": [
            {"id": "region", "label": "Region us-east-1", "kind": "region", "parent": None, "resource_ids": []},
            {"id": "vpc", "label": "VPC shop-vpc", "kind": "vpc", "parent": "region", "resource_ids": []},
            {"id": "az-a", "label": "AZ us-east-1a", "kind": "az", "parent": "vpc", "resource_ids": [], "az": "us-east-1a"},
            {"id": "az-b", "label": "AZ us-east-1b", "kind": "az", "parent": "vpc", "resource_ids": [], "az": "us-east-1b"},
            {"id": "db-a", "label": "Private subnet db-a", "kind": "subnet", "parent": "az-a", "resource_ids": [], "public": False},
            {"id": "db-b", "label": "Private subnet db-b", "kind": "subnet", "parent": "az-b", "resource_ids": [], "public": False}],
            "nodes": [
                {"id": "n1", "label": "Aurora writer orders-writer", "detail": "db.r6g.large · the only instance", "type": "rds.instance", "service": "rds", "group": "db-b", "state": "retained", "resource_ids": []},
                {"id": "n2", "label": "Aurora reader (proposed)", "detail": "same class, us-east-1a", "type": "rds.instance", "service": "rds", "group": "db-a", "state": "proposed", "resource_ids": []},
                {"id": "n3", "label": "ECS service order-api", "detail": "connects through the cluster endpoint", "type": "ecs.service", "service": "ecs", "group": "vpc", "state": "changed", "resource_ids": []},
                {"id": "n4", "label": "Shared admin secret", "detail": "replace with per-service users", "type": "secretsmanager.secret", "service": "secretsmanager", "group": "vpc", "state": "removal_candidate", "resource_ids": []}],
            "edges": [
                {"id": "e1", "source": "n3", "target": "n1", "label": "writer endpoint :5432", "state": "observed_configuration", "evidence_ids": ["e1"]},
                {"id": "e2", "source": "n1", "target": "n2", "label": "replication", "state": "proposed", "evidence_ids": []}]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "diagram-graph.json").write_text(json.dumps(graph))
            run = run_python(str(DIAGRAM), "--graph", str(root / "diagram-graph.json"), "--output", str(root / "out"), "--name", "diagram",
                             "--icons", str(root / "none"), capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
            out = json.loads(run.stdout)
            self.assertEqual((out["status"], out["coverage"], out["audit"]), ("drawn", "not_checked", "pass"))
            svg = (root / "out/diagram.aws.svg").read_text()
            for state in ("proposed", "changed", "removal candidate"):
                self.assertIn(f">{state}</text>", svg, f"{state} tag on the node")
            self.assertIn('data-state="retained"', svg)
            self.assertIn("Proposed path", svg, "legend names the proposed edge style")
            self.assertEqual(ids_in(svg, "edge"), {"e1", "e2"})
            # the renderer alone, as a module: wrapping keeps long names inside the box
            lines, truncated = aws.wrap("shopnow-data-dbcluster-a7sa5hydmrzh-very-long-identifier", aws.LABEL_SIZE, 150, 3)
            self.assertTrue(lines and not truncated)
            self.assertTrue(all(aws.text_width(line, aws.LABEL_SIZE) <= 150 for line in lines))
            lines, truncated = aws.wrap(" ".join(["word"] * 60), aws.DETAIL_SIZE, 150, 2)
            self.assertTrue(truncated and lines[-1].endswith("…"))


def workload_graph():
    """Region > VPC (two AZs, public / app / db subnets; db-a holds nothing) beside the regional services: an ALB and
    an ECS service deployed across both app subnets (a span with subnet_ids), an EC2 instance marked as a single point
    of failure in an SG frame, an aggregate of log groups, an external Bedrock call and a CI/CD chain."""
    def subnet(sid, az, label, public=False):
        return {"id": sid, "kind": "subnet", "parent": f"az-{az}", "label": label, "public": public, "resource_ids": []}
    groups = [{"id": "region", "kind": "region", "label": "Region us-east-1", "resource_ids": []},
              {"id": "vpc", "kind": "vpc", "parent": "region", "label": "VPC shop-vpc 10.70.0.0/16", "resource_ids": []},
              {"id": "az-a", "kind": "az", "parent": "vpc", "label": "AZ us-east-1a", "az": "us-east-1a"},
              {"id": "az-b", "kind": "az", "parent": "vpc", "label": "AZ us-east-1b", "az": "us-east-1b"},
              subnet("pub-a", "a", "Public subnet public-a 10.70.0.0/24", True), subnet("pub-b", "b", "Public subnet public-b 10.70.1.0/24", True),
              subnet("app-a", "a", "Private subnet app-a 10.70.10.0/24"), subnet("app-b", "b", "Private subnet app-b 10.70.11.0/24"),
              subnet("db-a", "a", "Private subnet db-a 10.70.20.0/24"), subnet("db-b", "b", "Private subnet db-b 10.70.21.0/24"),
              {"id": "span", "kind": "subnet-span", "parent": "vpc", "label": "Subnets app-a · app-b (us-east-1a, us-east-1b)",
               "subnet_ids": ["app-a", "app-b"], "resource_ids": []},
              {"id": "svc", "kind": "services", "parent": "region", "label": "Regional services", "resource_ids": []}]
    node = lambda nid, kind, group, label, detail="", **extra: dict({"id": nid, "type": kind, "group": group, "label": label, "detail": detail,  # noqa: E731
                                                                    "state": "observed", "resource_ids": [nid]}, **extra)
    nodes = [node("nat", "ec2.nat-gateway", "pub-a", "NAT gateway nat-a", "public · zonal · nat-08a5255496c0211af"),
             node("alb", "elbv2.load-balancer", "span", "Load balancer internal", "internal · HTTP:80 · no TLS listener"),
             node("ecs", "ecs.service", "span", "ECS service catalog-api", "FARGATE · 2/2 tasks · :8000"),
             node("vm", "ec2.instance", "app-a", "EC2 instance chatbot", "t3.large · us-east-1a · i-07b4811fdf0b209bf", spof="SPOF: single instance, no ASG (1a)"),
             node("db", "rds.instance", "db-b", "RDS instance writer", "db.r6g.large · writer · us-east-1b"),
             node("sgs", "ec2.security-group", "vpc", "Security groups × 2", "1 attached · red frame on each",
                  members=[{"id": "sg-a", "native_id": "sg-0313f6fd483968235", "name": "chatbot-sg", "detail": ""}]),
             node("pipe", "codepipeline.pipeline", "svc", "CodePipeline shop", "pipeline type V2"),
             node("build", "codebuild.project", "svc", "CodeBuild project shop"),
             node("art", "s3.bucket", "svc", "S3 bucket shop-cicd-artifacts", "versioning off · SSE-S3"),
             node("secret", "secretsmanager.secret", "svc", "Secrets × 1", "shop/db · no rotation"),
             node("alarm", "cloudwatch.alarm", "svc", "CloudWatch alarms × 1", "ECS · CPUUtilization > 80"),
             node("logs", "logs.group", "svc", "Log groups × 4", "/shop/* · no retention"),
             node("ai", "bedrock", "svc", "Amazon Bedrock", "bedrock:* on * (declared)", external=True, state="declared")]
    edges = [{"id": "reg", "source": "alb", "target": "ecs", "label": "registered target", "state": "observed_configuration"},
             {"id": "sql", "source": "ecs", "target": "db", "label": "PostgreSQL 5432", "state": "declared"},
             {"id": "sec", "source": "ecs", "target": "secret", "label": "Shared secret", "state": "declared"},
             {"id": "ask", "source": "vm", "target": "ai", "label": "bedrock:InvokeModel", "state": "declared"},
             {"id": "att", "source": "vm", "target": "sgs", "label": "attached to", "state": "observed_configuration", "target_resources": ["sg-a"]},
             {"id": "ci", "source": "pipe", "target": "build", "label": "triggers", "state": "observed_configuration"}]
    return {"title": "shop: current architecture", "eyebrow": "Current state (as-is) · account 111122223333 · us-east-1",
            "subtitle": "Placement from the inventory.", "groups": groups, "nodes": nodes, "edges": edges}


class CardStyleTests(unittest.TestCase):
    """The drawing in the style of the earlier hand-drawn current-state diagram, made by code: cards, compact subnets,
    a regional services panel by purpose, short mono connector tags, single points of failure and a legend strip."""

    def render(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        graph = workload_graph()
        qa = aws.render(graph, Path(tmp.name), "as-is", None, None, None)
        self.svg_path = Path(tmp.name) / "as-is.aws.svg"
        return graph, qa, self.svg_path.read_text()

    def test_one_drawing_with_cards_icon_left_and_mono_details(self):
        graph, qa, svg = self.render()
        self.assertEqual((qa["status"], qa["size"]["views"]), ("pass", 1), qa["checks"])
        self.assertEqual(diagram.audit(graph, self.svg_path, require_coverage=False)["status"], "pass", "every graph id once in the drawing")
        kit.scan_svg(svg)
        card = re.search(r'<g data-node-id="vm" data-state="observed" data-spof="true"><title>[^<]*</title><rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)"', svg)
        self.assertIsNotNone(card, "a card rect opens the node")
        cx, cy, cw = map(float, card.groups())
        self.assertEqual(cw, aws.NODE_W)
        tile = re.search(r'<g data-node-id="vm"[^>]*>.*?<rect x="([\d.]+)" y="([\d.]+)" width="32" height="32"', svg)
        self.assertAlmostEqual(float(tile.group(1)), cx + aws.CARD_PAD, delta=0.2, msg="the service icon (here its tag) sits on the left of the card")
        name = re.search(r'<text x="([\d.]+)" y="[\d.]+" font-size="12" font-weight="600" fill="#232F3E">EC2 instance chatbot<', svg)
        self.assertAlmostEqual(float(name.group(1)), cx + aws.TEXT_X, delta=0.2, msg="the bold name is right of the icon")
        self.assertRegex(svg, rf'font-size="{aws.NODE_DETAIL_SIZE}" fill="#545B64" font-family="{re.escape(aws.MONO)}">t3\.large · us-east-1a<', "facts in mono")
        self.assertRegex(svg, rf'font-family="{re.escape(aws.MONO)}">i-07b4…09bf<', "the raw id moves to a short mono id line")
        self.assertRegex(svg, r'<svg [^>]*role="img"[^>]*aria-labelledby="as-is-[0-9a-f]{6}-title as-is-[0-9a-f]{6}-desc"')
        self.assertIn(">CURRENT STATE (AS-IS) · ACCOUNT 111122223333 · US-EAST-1<", svg, "the eyebrow, uppercase mono")
        self.assertIn(">shop: current architecture<", svg); self.assertIn(">Placement from the inventory.<", svg)

    def test_empty_subnet_is_a_short_band_and_a_span_sits_inside_its_subnets(self):
        graph = workload_graph()
        view = aws.layout_view(graph)
        boxes = view["boxes"]
        self.assertEqual(boxes["db-a"][3], aws.EMPTY_H, "a subnet with nothing in it is a short band with its title")
        self.assertGreater(boxes["db-b"][3], aws.EMPTY_H)
        self.assertEqual(boxes["db-a"][1], boxes["db-b"][1], "the tiers still line up across the AZ columns")
        span, app_a, app_b = boxes["span"], boxes["app-a"], boxes["app-b"]
        self.assertEqual(app_a[1], app_b[1])
        self.assertTrue(app_a[0] < span[0] < app_a[0] + app_a[2] and app_b[0] < span[0] + span[2] < app_b[0] + app_b[2],
                        "the band runs from inside app-a to inside app-b, across the AZ gap")
        self.assertTrue(app_a[1] < span[1] and span[1] + span[3] <= app_a[1] + app_a[3], "inside the app tier, under the subnets' own components")
        self.assertLess(boxes["vm"][1] + boxes["vm"][3], span[1])
        for n in ("alb", "ecs"):
            self.assertTrue(span[0] <= boxes[n][0] and boxes[n][0] + boxes[n][2] <= span[0] + span[2])
        _, _, svg = self.render()
        self.assertGreater(svg.index('data-group-id="span"'), svg.index('data-group-id="app-b"'), "the band is drawn over its subnets")

    def test_regional_services_panel_groups_cards_by_purpose(self):
        graph = workload_graph()
        panel = aws.panel_groups(graph)
        where = {n["id"]: n["group"] for n in panel["nodes"]}
        self.assertEqual(where["pipe"], "~cat:svc:cicd"); self.assertEqual(where["build"], "~cat:svc:cicd")
        self.assertEqual(where["art"], "~cat:svc:cicd", "an artifact bucket sits with CI/CD, not with data")
        self.assertEqual((where["secret"], where["alarm"], where["logs"], where["ai"]), ("~cat:svc:security", "~cat:svc:observability", "~cat:svc:observability", "~cat:svc:ai"))
        view = aws.layout_view(graph)
        svc, vpc = view["boxes"]["svc"], view["boxes"]["vpc"]
        if svc[0] + svc[2] + aws.GAP_X + vpc[2] <= aws.FIT_W:
            self.assertLess(svc[0], vpc[0], "the panel is on the left of the VPC when both fit the page width")
        else:
            self.assertGreaterEqual(svc[1], vpc[1] + vpc[3], "else the panel sits under the VPC")
            self.assertLessEqual(max(svc[0] + svc[2], vpc[0] + vpc[2]), aws.FIT_W + aws.MARGIN, "and the drawing keeps to the page width")
        _, _, svg = self.render()
        for key, heading in (("cicd", "CI/CD"), ("security", "SECURITY &amp; IDENTITY"), ("observability", "OBSERVABILITY"), ("ai", "AI / ML")):
            self.assertRegex(svg, rf'<g data-category="{key}"><text [^>]*font-family="{re.escape(aws.MONO)}" letter-spacing="1.2">{re.escape(heading)}</text>')
        self.assertNotIn('data-group-id="~cat', svg, "the sections are drawing groups, not graph ids")
        # a services group that is the drawing (a pipeline's stages joined by connectors) keeps its grid
        alone = {"groups": [{"id": "svc", "kind": "services", "label": "Regional services"}],
                 "nodes": [{"id": f"s{k}", "type": "codebuild.project" if k % 2 else "sns.topic", "group": "svc", "label": f"Stage {k}"} for k in range(6)],
                 "edges": [{"id": f"e{k}", "source": f"s{k}", "target": f"s{k + 1}", "label": "next"} for k in range(5)]}
        self.assertFalse(any(g["kind"] == "category" for g in aws.panel_groups(alone)["groups"]))

    def test_single_point_of_failure_ring_caption_and_legend(self):
        _, qa, svg = self.render()
        node = re.search(r'<g data-node-id="vm" data-state="observed" data-spof="true">(.*?)</g>(?=<g data-node-id|<g |</g>)', svg, re.S).group(1)
        self.assertRegex(node, r'<rect [^>]*fill="none" stroke="#DD344C" stroke-width="1.2" stroke-dasharray="4,3"/>', "a dashed red ring around the card")
        self.assertIn('font-style="italic" fill="#DD344C">SPOF: single instance, no ASG (1a)</text>', node, "a short red italic caption")
        self.assertIn(">SPOF</text>", node)
        legend = svg[svg.index(">LEGEND<"):]
        for text in (aws.SPOF_LEGEND, aws.AGGREGATE_LEGEND, aws.EXTERNAL_LEGEND, aws.SPAN_LEGEND, aws.EDGE_STATES["observed_configuration"][2],
                     aws.EDGE_STATES["declared"][2], aws.ZONES["security-group"][3], aws.SUBNET_LEGEND["public-subnet"], aws.SUBNET_LEGEND["subnet"]):
            self.assertIn(f">{esc_xml(text)}<", legend, text)
        self.assertRegex(svg, r'<line x1="24" y1="[\d.]+" x2="[\d.]+" y2="[\d.]+" stroke="#D5DBDB" stroke-width="0.8"/>', "the legend strip sits under a hairline")
        self.assertRegex(svg, r'<g data-node-id="ai" data-state="declared"><title>[^<]*</title><rect [^>]*fill="#F2F3F3"', "an external component has a grey card")
        self.assertIn(">chatbot-sg<", svg); self.assertIn(">sg-0313…8235<", svg)
        self.assertRegex(svg, r'data-frame-for="vm" data-kind="security-group"', "the security group stays a frame around the card")

    def test_connector_tags_are_short_uppercase_mono_on_a_plate(self):
        self.assertEqual(aws.edge_tag("registered target"), "TARGET")
        self.assertEqual(aws.edge_tag("Database endpoint"), "DB ENDPOINT")
        self.assertEqual(aws.edge_tag("PostgreSQL 5432"), "POSTGRESQL 5432")
        long = aws.edge_tag("the application reads the shared administrator secret at start")
        self.assertTrue(len(long) <= aws.EDGE_TAG_MAX and long.endswith("…") and " " in long, long)
        _, _, svg = self.render()
        inline = 0
        for eid, tag in (("reg", "TARGET"), ("sql", "POSTGRESQL 5432"), ("sec", "SECRET")):
            label = re.search(rf'<g data-label-for="{eid}">(<rect .*?)</g>', svg)
            if label is None:
                continue  # placed as a numbered marker when there was no room (explained under the legend)
            inline += 1
            self.assertRegex(label.group(1), r'^<rect [^>]*fill="#FFFFFF"', "a white plate keeps the line visible beside the tag")
            self.assertIn(f'font-family="{aws.MONO}" letter-spacing="{aws.LABEL_SPACING}">{tag}<', label.group(1))
        self.assertGreaterEqual(inline, 2)
        self.assertGreaterEqual(svg.count('data-label-for="'), 4)
        solid = re.search(r'<g data-edge-id="reg"><title>[^<]*</title><path [^>]*>', svg).group(0)
        dashed = re.search(r'<g data-edge-id="sql"><title>[^<]*</title><path [^>]*>', svg).group(0)
        self.assertNotIn("stroke-dasharray", solid, "a relationship read from the configuration is solid")
        self.assertIn(f'stroke="{aws.BLUE}"', dashed); self.assertIn('stroke-dasharray="4,3"', dashed, "one declared in a template or source is dashed")
        self.assertIn("PostgreSQL 5432: ECS service catalog-api → RDS instance writer", svg, "the full label stays in the connector's title")

    def test_new_texts_are_translated_with_the_drawing(self):
        graph = workload_graph()
        words = aws.renderer_words()
        for text in (aws.SPOF_LEGEND, "CI/CD", "Security & identity", "Current state", aws.EXTERNAL_LEGEND):
            self.assertIn(text, words)
        texts = aws.graph_texts(graph)
        self.assertIn("SPOF: single instance, no ASG (1a)", texts); self.assertIn(graph["eyebrow"], texts)
        moved = aws.translated_graph(graph, lambda t: "T:" + t)
        self.assertEqual(next(n for n in moved["nodes"] if n["id"] == "vm")["spof"], "T:SPOF: single instance, no ASG (1a)")
        self.assertEqual(moved["eyebrow"], "T:" + graph["eyebrow"])


def esc_xml(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


class AnnotationTests(unittest.TestCase):
    """diagram.py passes what the drawing needs from the run: single points of failure from the review's findings,
    public subnets from the route tables and the snapshot's context line, and richer facts from the inventory."""

    def test_findings_mark_single_points_of_failure(self):
        inv = inventory()
        inv["resources"] += [res("ec2.instance", "i-07b4811fdf0b209bf", {"InstanceId": "i-07b4811fdf0b209bf", "InstanceType": "t3.large", "SubnetId": "subnet-a",
                                                                         "VpcId": "vpc-1", "Placement": {"AvailabilityZone": "us-east-1a"}}, ["e1"], name="chatbot"),
                             res("ec2.instance", "i-bastion", {"InstanceId": "i-bastion", "InstanceType": "t3.small", "SubnetId": "subnet-b", "VpcId": "vpc-1",
                                                               "Placement": {"AvailabilityZone": "us-east-1b"}}, ["e1"], name="bastion")]
        cluster = next(r for r in inv["resources"] if r["type"] == "rds.cluster")
        cluster["attributes"]["DBClusterMembers"] = [{"DBInstanceIdentifier": "writer", "IsClusterWriter": True}]
        rid = lambda kind, native: f"{ACCOUNT}:{REGION}:{kind}:{native}"  # noqa: E731
        findings = {"checks": [
            {"id": "f1", "rule_id": "EC2_SINGLE_INSTANCE_NO_ASG", "status": "WARN", "severity": "MEDIUM", "resource_id": rid("ec2.instance", "i-07b4811fdf0b209bf")},
            {"id": "f2", "rule_id": "EC2_SINGLE_INSTANCE_NO_ASG", "status": "WARN", "severity": "LOW", "resource_id": rid("ec2.instance", "i-bastion")},
            {"id": "f3", "rule_id": "AURORA_SINGLE_INSTANCE", "status": "FAIL", "severity": "HIGH", "resource_id": rid("rds.cluster", "orders")},
            {"id": "f4", "rule_id": "ELB_TLS_LISTENER", "status": "WARN", "severity": "MEDIUM", "resource_id": rid("ec2.instance", "i-bastion")}]}
        graph = diagram.graph_from_inventory(inv)
        self.assertEqual(diagram.annotate_spof(graph, findings, inv), 2)
        marked = {n["label"]: (n["spof"], n["spof_findings"]) for n in graph["nodes"] if n.get("spof")}
        self.assertEqual(marked, {"EC2 instance chatbot": ("SPOF: single instance, no ASG (1a)", ["f1"]),
                                  "RDS instance writer": ("SPOF: single writer, no reader (1b)", ["f3"])},
                         "an administration host at LOW is no SPOF; a single Aurora writer is marked on its instance")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory.json").write_text(json.dumps(inv))
            (root / "04-review").mkdir()
            (root / "04-review/findings.json").write_text(json.dumps(findings))
            run = run_python(str(DIAGRAM), "--inventory", str(root / "inventory.json"), "--output", str(root / "04-review/diagrams"), "--name", "as-is",
                             "--icons", str(root / "none"), capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
            svg = (root / "04-review/diagrams/as-is.aws.svg").read_text()
            self.assertEqual(svg.count('data-spof="true"'), 2, "the findings beside the output folder are read by default")
            self.assertIn("SPOF: single writer, no reader (1b)", svg)
            inputs = json.loads((root / "04-review/diagrams/as-is.render.json").read_text())
            self.assertTrue(any(n.get("spof") for n in inputs["graph"]["nodes"]), "a translated report redraws the marks")

    def test_route_tables_decide_public_subnets_of_an_edited_graph_and_details_come_from_attributes(self):
        inv = inventory()
        inv["resources"].append(res("ec2.route-table", "rtb-1", {"VpcId": "vpc-1", "Routes": [{"DestinationCidrBlock": "0.0.0.0/0", "GatewayId": "igw-1", "State": "active"}],
                                                                "Associations": [{"SubnetId": "subnet-pa"}, {"SubnetId": "subnet-pb"}]}, ["e1"]))
        for r in inv["resources"]:
            if r["type"] == "ec2.subnet":
                r["attributes"]["MapPublicIpOnLaunch"] = False
            if r["type"] == "elbv2.load-balancer":
                r["observations"] = {"listeners": {"status": "ok", "data": {"Listeners": [{"Protocol": "HTTP", "Port": 80}]}}}
            if r["type"] == "ecs.service":
                r["attributes"].update(runningCount=2, loadBalancers=[{"containerPort": 8000}])
            if r["type"] == "rds.cluster":
                r["attributes"]["DBClusterMembers"] = [{"DBInstanceIdentifier": "writer", "IsClusterWriter": True}]
        graph = diagram.graph_from_inventory(inv)
        old = json.loads(json.dumps(graph))
        for g in old["groups"]:
            if g["kind"] == "subnet":
                g["public"] = False
                g["label"] = g["label"].replace("Public subnet", "Private subnet")
            old.pop("eyebrow", None)
        diagram.annotate_context(old, inv)
        labels = {g["id"]: (g["label"], g["public"]) for g in old["groups"] if g["kind"] == "subnet"}
        self.assertEqual(labels["subnet-pa"], ("Public subnet public-a 10.70.0.0/24", True), "an edited graph is corrected from the route tables")
        self.assertEqual(labels["subnet-a"], ("Private subnet app-a 10.70.10.0/24", False))
        self.assertIn("account " + ACCOUNT, old["eyebrow"])
        details = {n["label"]: n["detail"] for n in graph["nodes"]}
        self.assertEqual(details["Load balancer internal"], "internal · HTTP:80 · no TLS listener")
        self.assertEqual(details["ECS service catalog-api"], "FARGATE · 2/2 tasks · :8000 · subnets app-a, app-b")
        self.assertIn("1 writer, no reader", details["RDS cluster orders"])
        self.assertEqual(details["RDS instance writer"], "db.r6g.large · writer · us-east-1b")
        self.assertIn("NAT gateway nat-a", details)
        cluster = next(n for n in graph["nodes"] if n["label"] == "RDS cluster orders")
        self.assertEqual(next(g for g in graph["groups"] if g["id"] == cluster["group"])["kind"], "subnet-span", "a cluster is drawn across its DB subnet group")


if __name__ == "__main__":
    unittest.main()
