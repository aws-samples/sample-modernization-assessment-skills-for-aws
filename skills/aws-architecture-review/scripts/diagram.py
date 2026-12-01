#!/usr/bin/env python3
"""Build the evidence graph for the current-state diagram, draw it in AWS style, and audit the drawing.

The graph has groups (region > VPC > Availability Zone > subnet, plus a group for regional services) and
nodes placed by their recorded subnet, AZ or VPC. Every in-scope inventory resource and every architectural
CloudFormation resource of the workload must belong to a node or group; aggregation is allowed
("security groups x 11" keeps all eleven IDs), omission is not. The audit fails when:

- an in-scope resource, subnet, AZ or VPC is missing from the graph (coverage), or
- the final SVG lacks a data-node-id / data-group-id / data-edge-id for any graph node, group or edge.

The drawing (<name>.aws.svg / .aws.html) is made by aws_diagram.py from the graph: AWS zone containers with the
official badges, nodes with the official service icons (from the aws-diagram-design companion skill when it is
installed), orthogonal connectors, a title and a legend; its geometry checks are written to diagram-qa.json and the
audit (ids and coverage) to diagram-audit.json in the same run. No agent redraw is needed. `--d2` additionally writes the
D2 source and its render as a structural cross-check when d2 is installed.

  diagram.py --inventory SNAP/inventory.json [--scope SNAP/scope-resources.json] --output DIR      # build + draw + audit
  diagram.py --graph graph.json [--inventory ... --scope ...] --output DIR                           # agent graph
  diagram.py --audit-graph graph.json --audit-svg final.svg --inventory ... [--scope ...] --output DIR
"""
import argparse
from collections import defaultdict
import hashlib
import ipaddress
import json
import re
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from report_kit import scan_svg, english_errors  # noqa: E402  (shared, standard library only)
import aws_diagram  # noqa: E402  (same folder)

# Account-wide settings and governance trails are not workload architecture.
NOT_DRAWN = {"iam.account-summary", "s3.account-public-access-block", "cloudtrail.trail", "ssm.managed-instance",
             "autoscaling.launch-configuration", "discovery.tagged-resources"}


# CloudFormation types that are workload components even when the inventory does not list them.
ARCH_TYPES = {
    "AWS::ElastiCache::ReplicationGroup", "AWS::ElastiCache::CacheCluster", "AWS::ElastiCache::ServerlessCache",
    "AWS::ECR::Repository", "AWS::CodePipeline::Pipeline", "AWS::CodeBuild::Project", "AWS::CodeCommit::Repository",
    "AWS::SecretsManager::Secret", "AWS::EKS::Nodegroup", "AWS::SQS::Queue", "AWS::Lambda::Function",
    "AWS::DynamoDB::Table", "AWS::Kinesis::Stream", "AWS::StepFunctions::StateMachine", "AWS::ApiGateway::RestApi",
    "AWS::ApiGatewayV2::Api", "AWS::CloudFront::Distribution", "AWS::EFS::FileSystem", "AWS::OpenSearchService::Domain",
    "AWS::MSK::Cluster", "AWS::Cognito::UserPool", "AWS::CloudWatch::Dashboard", "AWS::Bedrock::Agent",
    "AWS::Bedrock::KnowledgeBase", "AWS::AutoScaling::AutoScalingGroup",
}
# Default node labels by resource type (the agent's edited graph may say more: roles, ports, versions).
TYPE_LABEL = {"ec2.instance": "EC2 instance", "ec2.nat-gateway": "NAT gateway", "ec2.internet-gateway": "Internet gateway", "ec2.vpc-endpoint": "VPC endpoint",
              "ec2.vpn-gateway": "VPN gateway", "ec2.transit-gateway": "Transit gateway", "rds.instance": "RDS instance", "rds.cluster": "RDS cluster",
              "elbv2.load-balancer": "Load balancer", "ecs.service": "ECS service", "ecs.cluster": "ECS cluster", "eks.cluster": "EKS cluster",
              "lambda.function": "Lambda function", "s3.bucket": "S3 bucket", "sns.topic": "SNS topic", "sqs.queue": "SQS queue", "dynamodb.table": "DynamoDB table",
              "elasticache.replication-group": "ElastiCache group", "elasticache.cluster": "ElastiCache cluster", "codepipeline.pipeline": "CodePipeline",
              "codebuild.project": "CodeBuild project", "codecommit.repository": "CodeCommit repository", "efs.file-system": "EFS file system",
              "opensearch.domain": "OpenSearch domain", "kinesis.stream": "Kinesis stream", "stepfunctions.state-machine": "Step Functions state machine",
              "apigateway.rest-api": "API Gateway", "apigatewayv2.api": "API Gateway", "cloudfront.distribution": "CloudFront distribution",
              "cognito.user-pool": "Cognito user pool", "kafka.cluster": "MSK cluster", "redshift.cluster": "Redshift cluster", "bedrock.agent": "Bedrock agent",
              "bedrock.knowledge-base": "Bedrock knowledge base", "sagemaker.endpoint": "SageMaker endpoint", "cloudwatch.dashboard": "CloudWatch dashboard",
              "ec2.vpc-peering": "VPC peering", "ec2.transit-gateway-attachment": "TGW attachment", "ec2.customer-gateway": "Customer gateway",
              "ec2.vpn-connection": "VPN connection", "directconnect.connection": "Direct Connect connection",
              "directconnect.gateway": "Direct Connect gateway", "directconnect.virtual-interface": "Direct Connect VIF"}
# Default edge labels for the inventory's relationship names.
RELATION_LABEL = {"member": "cluster member", "member_of": "member of", "associated_with": "associated with", "registered_target": "registered target", "routes_to": "routes to",
                  "configured_target": "configured target", "configured_dead_letter": "dead-letter queue",
                  "attached_to": "attached to", "targets": "targets", "listens_on": "listener", "uses": "uses", "writes_to": "writes to", "reads_from": "reads from",
                  "triggers": "triggers", "deploys_to": "deploys to", "publishes_to": "publishes to", "subscribes_to": "subscribes to", "logs_to": "logs to"}
AGGREGATE = {"ec2.security-group": "Security groups", "ec2.route-table": "Route tables", "elbv2.target-group": "Target groups",
             "logs.group": "Log groups", "cloudwatch.alarm": "CloudWatch alarms", "events.rule": "EventBridge rules",
             "ec2.flow-log": "VPC flow logs", "ec2.elastic-ip": "Elastic IPs", "acm.certificate": "ACM certificates",
             "wafv2.web-acl": "WAF Web ACLs", "kms.alias": "KMS keys", "secretsmanager.secret": "Secrets",
             "ecr.repository": "ECR repositories", "autoscaling.group": "Auto Scaling groups", "glue.database": "Glue databases",
             "glue.job": "Glue jobs", "iot.thing": "IoT things", "backup.plan": "Backup plans", "backup.vault": "Backup vaults"}


def name_tag(resource):
    for tag in resource["attributes"].get("Tags") or []:
        if isinstance(tag, dict) and tag.get("Key") == "Name":
            return tag.get("Value")
    return None


# ---------------------------------------------------------------------------
# Detail lines: the configuration facts a card shows under its name, read from the inventory attributes
# ---------------------------------------------------------------------------
ENGINE_NAMES = {"aurora-postgresql": "Aurora PostgreSQL", "aurora-mysql": "Aurora MySQL", "aurora": "Aurora MySQL", "postgres": "PostgreSQL",
                "mysql": "MySQL", "mariadb": "MariaDB", "oracle-ee": "Oracle EE", "oracle-se2": "Oracle SE2", "sqlserver-se": "SQL Server SE",
                "sqlserver-ee": "SQL Server EE", "sqlserver-ex": "SQL Server Express", "sqlserver-web": "SQL Server Web", "redis": "Redis",
                "valkey": "Valkey", "memcached": "Memcached"}


def az_short(az):
    """us-east-1a -> 1a: the zone as the drawing's AZ columns already name the region."""
    return re.sub(r"^[a-z]{2}(?:-gov)?-[a-z]+-", "", str(az or ""))


def facts(*parts):
    return " · ".join(str(p) for p in parts if p not in (None, "", []))


def common_prefix(names, stop="-/"):
    """The prefix every name shares, cut after its last separator ("shopnow-" of shopnow-app-a and shopnow-db-b)."""
    names = [str(n) for n in names if n]
    if len(names) < 2:
        return ""
    head = names[0]
    for n in names[1:]:
        while head and not n.startswith(head):
            head = head[:-1]
    cut = max(head.rfind(c) for c in stop)
    return head[:cut + 1] if cut >= 0 else ""


def short_names(names, prefix=None, limit=3):
    """Names without a shared prefix, at most `limit` of them and a "+N" for the rest."""
    names = [str(n) for n in names if n]
    prefix = common_prefix(names) if prefix is None else prefix
    out = [n[len(prefix):] if prefix and n.startswith(prefix) and len(n) > len(prefix) else n for n in names]
    return ", ".join(out[:limit]) + (f" +{len(out) - limit}" if len(out) > limit else "")


CFN_TAIL = re.compile(r"-[A-Za-z0-9]{12,13}$")  # the random tail CloudFormation appends to generated names


def strip_cfn(name):
    name = str(name or "")
    tail = name[-13:]
    return CFN_TAIL.sub("", name) if re.search(r"[A-Z]", tail) and re.search(r"\d", tail) else name


def listeners_of(lb):
    data = ((lb.get("observations") or {}).get("listeners") or {}).get("data") or {}
    return data.get("Listeners") if isinstance(data, dict) else None


def resource_detail(r, ctx):
    """One or two short lines of configuration facts for a node, from the resource's attributes only: instance class
    and zone, listener ports and TLS, task counts and ports, engine and replicas, logging and endpoint settings. Raw
    resource ids at the end become the card's short id line."""
    a, kind = r["attributes"], r["type"]
    if kind == "ec2.instance":
        tags = {t.get("Key"): t.get("Value") for t in a.get("Tags") or [] if isinstance(t, dict)}
        group = tags.get("eks:nodegroup-name")
        return facts(a.get("InstanceType"), (a.get("Placement") or {}).get("AvailabilityZone"), f"node group {group}" if group else "", a.get("InstanceId") or r["native_id"])
    if kind == "ec2.nat-gateway":
        return facts(a.get("ConnectivityType"), a.get("AvailabilityMode") or "", a.get("NatGatewayId") or r["native_id"])
    if kind == "ec2.internet-gateway":
        attached = any((x.get("State") or "available") in {"available", "attached"} for x in a.get("Attachments") or [])
        return facts("attached" if attached else "detached", a.get("InternetGatewayId") or r["native_id"])
    if kind == "ec2.vpc-endpoint":
        policy = str(a.get("PolicyDocument") or "")
        full = '"Action":"*"' in policy.replace(" ", "") and '"Resource":"*"' in policy.replace(" ", "")
        return facts(a.get("VpcEndpointType"), "policy: full access" if full else "", a.get("VpcEndpointId") or r["native_id"])
    if kind == "rds.instance":
        role = ctx["db_roles"].get(a.get("DBInstanceIdentifier") or r["native_id"])
        multi = "Multi-AZ" if a.get("MultiAZ") and not str(a.get("Engine", "")).startswith("aurora") else ""
        return facts(a.get("DBInstanceClass"), role, multi, a.get("AvailabilityZone"))
    if kind == "rds.cluster":
        members = a.get("DBClusterMembers") or []
        readers = sum(1 for m in members if not m.get("IsClusterWriter"))
        engine = ENGINE_NAMES.get(a.get("Engine"), a.get("Engine") or "")
        roles = (f"{len(members) - readers} writer, {readers or 'no'} reader{'s' if readers > 1 else ''}" if any("IsClusterWriter" in m for m in members)
                 else f"{len(members)} instance{'s' if len(members) != 1 else ''}")
        return facts(f"{engine} {a.get('EngineVersion') or ''}".strip(), roles,
                     f"backup {a['BackupRetentionPeriod']} d" if a.get("BackupRetentionPeriod") is not None else "",
                     "deletion protection off" if a.get("DeletionProtection") is False else "")
    if kind == "elbv2.load-balancer":
        listeners = listeners_of(r)
        ports = ", ".join(f"{x.get('Protocol')}:{x.get('Port')}" for x in listeners or [])
        tls = any(x.get("Protocol") in {"HTTPS", "TLS"} for x in listeners or [])
        return facts(a.get("Scheme"), ports, "" if listeners is None or tls else "no TLS listener")
    if kind == "ecs.service":
        net = ((a.get("networkConfiguration") or {}).get("awsvpcConfiguration") or {})
        placed = [name_tag(ctx["subnets"][x]) or x for x in (net.get("subnets") or []) if x in ctx["subnets"]]
        ports = ", ".join(f":{lb['containerPort']}" for lb in a.get("loadBalancers") or [] if lb.get("containerPort"))
        tasks = f"{a['runningCount']}/{a.get('desiredCount')} tasks" if a.get("runningCount") is not None else f"desired {a.get('desiredCount')}"
        return facts(a.get("launchType") or "capacity provider", tasks, ports, f"subnets {short_names(placed, ctx['prefix'] or '')}" if placed else "")
    if kind == "ecs.cluster":
        insights = next((s.get("value") for s in a.get("settings") or [] if s.get("name") == "containerInsights"), None)
        return facts(f"{a['activeServicesCount']} services" if a.get("activeServicesCount") is not None else "",
                     f"{a['runningTasksCount']} tasks" if a.get("runningTasksCount") is not None else "",
                     {"disabled": "Container Insights off", "enabled": "Container Insights on", "enhanced": "Container Insights enhanced"}.get(insights, ""))
    if kind == "eks.cluster":
        vpc_cfg = a.get("resourcesVpcConfig") or {}
        logging = [x for x in (a.get("logging") or {}).get("clusterLogging") or [] if x.get("enabled")]
        endpoint = "public endpoint" if vpc_cfg.get("endpointPublicAccess") else "private endpoint" if vpc_cfg.get("endpointPrivateAccess") else ""
        return facts(f"Kubernetes {a.get('version', '')}".strip(), endpoint, "control-plane logs off" if "logging" in a and not logging else "")
    if kind == "lambda.function":
        return facts(a.get("Runtime"), f"{a['MemorySize']} MB" if a.get("MemorySize") else "", ", ".join(a.get("Architectures") or []))
    if kind == "s3.bucket":
        obs = r.get("observations") or {}
        versioning = ((obs.get("versioning") or {}).get("data") or {}).get("Status") if (obs.get("versioning") or {}).get("status") == "ok" else None
        rules = ((((obs.get("encryption") or {}).get("data") or {}).get("ServerSideEncryptionConfiguration") or {}).get("Rules") or [])
        sse = ((rules[0].get("ApplyServerSideEncryptionByDefault") or {}).get("SSEAlgorithm") if rules else "")
        return facts("versioning on" if versioning == "Enabled" else "versioning off" if (obs.get("versioning") or {}).get("status") == "ok" else "",
                     {"AES256": "SSE-S3", "aws:kms": "SSE-KMS", "aws:kms:dsse": "DSSE-KMS"}.get(sse, sse or ""))
    if kind == "sns.topic":
        confirmed = a.get("SubscriptionsConfirmed")
        return f"{confirmed} subscriptions" if confirmed is not None else ""
    if kind == "codepipeline.pipeline":
        return f"pipeline type {a['pipelineType']}" if a.get("pipelineType") else ""
    if kind in {"elasticache.replication-group", "elasticache.cluster"}:
        count = len(a.get("MemberClusters") or []) or a.get("NumCacheNodes")
        return facts(f"{ENGINE_NAMES.get(a.get('Engine'), a.get('Engine') or '')} {a.get('CacheNodeType') or ''}".strip(),
                     f"{count} node{'s' if count and count > 1 else ''}" if count else "",
                     "no TLS" if a.get("TransitEncryptionEnabled") is False else "", "no AUTH" if a.get("AuthTokenEnabled") is False else "",
                     "no failover" if a.get("AutomaticFailover") == "disabled" else "")
    if kind == "dynamodb.table":
        return facts(((a.get("BillingModeSummary") or {}).get("BillingMode") or "").replace("PAY_PER_REQUEST", "on demand").lower(), a.get("TableClass") or "")
    if kind == "sqs.queue":
        return facts("FIFO" if str(r["native_id"]).endswith(".fifo") else "standard", "dead-letter queue set" if a.get("RedrivePolicy") else "")
    return ""


def aggregate_detail(kind, members, ctx):
    """The facts of an aggregate card (security groups × 11): what its members have in common, or their names."""
    rs = [ctx["by_id"][m] for m in members if m in ctx["by_id"]]
    names = [strip_cfn(r["attributes"].get("logGroupName") or r["attributes"].get("repositoryName") or r["attributes"].get("Name") or r["name"]) for r in rs]
    if kind == "ec2.security-group":
        attached = len({rel["target"] for rel in ctx["relationships"] if rel["target"] in set(members) and rel.get("relation") in {"attached_to", "associated_with"}})
        return f"{attached} attached · red frame on each" if attached else ""
    if kind == "ec2.route-table":
        igw = nat = local = 0
        for r in rs:
            routes = r["attributes"].get("Routes") or []
            if any(str(x.get("GatewayId") or "").startswith("igw-") for x in routes):
                igw += 1
            elif any(x.get("NatGatewayId") for x in routes):
                nat += 1
            else:
                local += 1
        return facts(f"{igw} to IGW" if igw else "", f"{nat} to NAT" if nat else "", f"{local} local only" if local else "")
    if kind == "elbv2.target-group":
        return short_names([f"{r['attributes'].get('TargetGroupName') or r['name']} :{r['attributes'].get('Port')}" for r in rs], "")
    if kind == "logs.group":
        retention = {r["attributes"].get("retentionInDays") for r in rs}
        prefix = common_prefix(names)
        return facts(f"{prefix}*" if prefix else short_names(names), "no retention" if retention == {None} else "")
    if kind == "cloudwatch.alarm" and len(rs) == 1:
        a = rs[0]["attributes"]
        op = {"GreaterThanThreshold": ">", "GreaterThanOrEqualToThreshold": "≥", "LessThanThreshold": "<", "LessThanOrEqualToThreshold": "≤"}.get(a.get("ComparisonOperator"), "")
        return facts(str(a.get("Namespace") or "").replace("AWS/", ""), f"{a.get('MetricName') or ''} {op} {a['Threshold']:g}".strip() if isinstance(a.get("Threshold"), (int, float)) else a.get("MetricName"))
    if kind == "events.rule":
        states = {str(r["attributes"].get("State") or "").lower() for r in rs} - {""}
        return facts(short_names(names), states.pop() if len(states) == 1 else "")
    if kind == "ec2.elastic-ip":
        nats = [ctx["nat_of_eip"][r["native_id"]] for r in rs if r["native_id"] in ctx["nat_of_eip"]]
        return f"for {' / '.join(nats)}" if nats else facts(f"{sum(1 for r in rs if r['attributes'].get('AssociationId'))} associated")
    if kind == "ecr.repository":
        mutable = {r["attributes"].get("imageTagMutability") for r in rs}
        scan = {bool((r["attributes"].get("imageScanningConfiguration") or {}).get("scanOnPush")) for r in rs}
        return facts(short_names(names), "tags mutable" if mutable == {"MUTABLE"} else "", "scan on push off" if scan == {False} else "")
    if kind == "secretsmanager.secret":
        return facts(short_names(names), "no rotation" if not any(r["attributes"].get("RotationEnabled") for r in rs) else "")
    if kind == "autoscaling.group":
        return facts(short_names(names), *[f"min {r['attributes'].get('MinSize')} max {r['attributes'].get('MaxSize')}" for r in rs[:1]])
    return short_names(names)


def load_scope(path):
    if not path or not Path(path).is_file():
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def required(inventory, scope):
    """(resource IDs, stack resource keys) that the drawing must cover."""
    ids = {r["id"] for r in inventory["resources"]} if scope is None else {x["id"] for x in scope.get("resources", [])}
    by_id = {r["id"]: r for r in inventory["resources"]}
    ids = {i for i in ids if i in by_id and by_id[i]["type"] not in NOT_DRAWN and by_id[i].get("level") != "account"}
    stack = set()
    if scope:
        physical = {r["native_id"] for r in inventory["resources"] if r["id"] in ids}
        for item in scope.get("stack_resources", []):
            if item.get("ResourceType") in ARCH_TYPES and item.get("PhysicalResourceId") not in physical:
                stack.add(f"{item['StackName']}/{item['LogicalResourceId']}")
    return ids, stack


def public_subnets(inventory):
    """Subnet IDs whose route table sends 0.0.0.0/0 (or ::/0) to an internet gateway: the explicit association, else the
    VPC's main route table. `MapPublicIpOnLaunch` only says whether instances get a public address by default, so a NAT
    subnet usually has it off and is still public."""
    tables = [r for r in inventory.get("resources", []) if r.get("type") == "ec2.route-table"]
    def to_igw(table):
        return any(str(route.get("GatewayId") or "").startswith("igw-") and route.get("State", "active") == "active"
                   and (route.get("DestinationCidrBlock") == "0.0.0.0/0" or route.get("DestinationIpv6CidrBlock") == "::/0")
                   for route in (table.get("attributes") or {}).get("Routes") or [])
    explicit, main = {}, {}
    for table in tables:
        for assoc in (table.get("attributes") or {}).get("Associations") or []:
            if assoc.get("SubnetId"):
                explicit[assoc["SubnetId"]] = table
            elif assoc.get("Main"):
                main[(table.get("attributes") or {}).get("VpcId")] = table
    out = set()
    for sub in (r for r in inventory.get("resources", []) if r.get("type") == "ec2.subnet"):
        table = explicit.get(sub["native_id"]) or main.get((sub.get("attributes") or {}).get("VpcId"))
        if table is not None and to_igw(table):
            out.add(sub["native_id"])
    return out, bool(tables)


def graph_from_inventory(inventory, scope=None):
    ids, stack_keys = required(inventory, scope)
    resources = [r for r in inventory["resources"] if r["id"] in ids]
    by_native = {r["native_id"]: r for r in resources}
    subnets = {r["native_id"]: r for r in resources if r["type"] == "ec2.subnet"}
    groups, nodes, place = {}, [], {}

    def group(gid, label, kind, parent=None, resource_ids=()):
        if gid not in groups:
            groups[gid] = {"id": gid, "label": label, "kind": kind, "parent": parent, "resource_ids": []}
        groups[gid]["resource_ids"] = sorted(set(groups[gid]["resource_ids"]) | set(resource_ids))
        return gid

    regions = sorted({r["region"] for r in resources if r["region"] not in {"global", "unknown"}} or set(inventory["regions"]))
    for region in regions:
        group(f"region-{region}", f"Region {region}", "region")
    for vpc in [r for r in resources if r["type"] == "ec2.vpc"]:
        cidr = vpc["attributes"].get("CidrBlock", "")
        title = f"VPC {name_tag(vpc)}" if name_tag(vpc) else "Default VPC" if vpc["attributes"].get("IsDefault") else f"VPC {vpc['native_id']}"
        group(vpc["native_id"], f"{title} {cidr}".strip(), "vpc", f"region-{vpc['region']}", [vpc["id"]])
    routed_public, have_routes = public_subnets(inventory)
    for sub in subnets.values():
        a = sub["attributes"]
        vpc, az = a.get("VpcId"), a.get("AvailabilityZone")
        parent = vpc if vpc in groups else group(vpc, f"VPC {vpc}", "vpc", f"region-{sub['region']}")
        az_id = group(f"az-{vpc}-{az}", f"AZ {az}", "az", parent)
        groups[az_id]["az"] = az
        public = sub["native_id"] in routed_public if have_routes else bool(a.get("MapPublicIpOnLaunch"))
        gid = group(sub["native_id"], f"{'Public' if public else 'Private'} subnet {name_tag(sub) or sub['native_id']} {a.get('CidrBlock', '')}".strip(), "subnet", az_id, [sub["id"]])
        groups[gid]["public"] = public
    class Services(dict):
        """Regional services group of a region; resources of no region (CloudFront, Route 53, global Web ACLs) go to one
        Global services group, made when the first one is placed."""
        def __missing__(self, region):
            self[region] = group("services-global", "Global services", "services")
            return self[region]
    services_group = Services({region: group(f"services-{region}", "Regional services", "services", f"region-{region}") for region in regions})

    def vpc_group(vpc, region):
        return vpc if vpc and vpc in groups else services_group[region]

    def subnet_or_vpc(subnet_ids, vpc, region):
        found = sorted(s for s in set(subnet_ids) if s in subnets)
        if len(found) == 1:
            return found[0]
        if found:
            # Deployed in several subnets (one per AZ): a span group inside the VPC, named after those subnets, so the
            # drawing says "in app-a and app-b" rather than dropping the resource to VPC level as if it had no subnet.
            # Subnet resource ids are kept in `subnet_ids`, not `resource_ids`, because the audit expects every subnet
            # to be drawn by its own subnet group.
            names = [name_tag(subnets[s]) or s for s in sorted(found, key=lambda x: (subnets[x]["attributes"].get("AvailabilityZone") or "", name_tag(subnets[x]) or x))]
            zones = sorted({subnets[s]["attributes"].get("AvailabilityZone") or "" for s in found} - {""})
            gid = group("span-" + "-".join(found), f"Subnets {' · '.join(names)} ({', '.join(zones)})", "subnet-span",
                        vpc_group(subnets[found[0]]["attributes"].get("VpcId"), region))
            groups[gid]["subnet_ids"] = found
            groups[gid]["availability_zones"] = zones
            return gid
        return vpc_group(vpc, region)

    attached = defaultdict(list)
    for r in resources:
        if r["type"] == "ec2.volume":
            for att in r["attributes"].get("Attachments", []):
                if att.get("InstanceId") in by_native:
                    attached[att["InstanceId"]].append(r["id"])
        elif r["type"] == "ec2.transit-gateway-attachment" and r["attributes"].get("ResourceType") != "vpc" and r["attributes"].get("TransitGatewayId") in by_native:
            attached[r["attributes"]["TransitGatewayId"]].append(r["id"])  # VPN, Direct Connect and peering attachments: on the hub's card
    vpc_names = [name_tag(r) for r in resources if r["type"] == "ec2.vpc" and name_tag(r)]
    db_roles = {}
    for r in resources:
        if r["type"] == "rds.cluster":
            for m in r["attributes"].get("DBClusterMembers") or []:
                if "IsClusterWriter" in m:
                    db_roles[m.get("DBInstanceIdentifier")] = "writer" if m["IsClusterWriter"] else "reader"
    nat_of_eip = {}
    for r in resources:
        if r["type"] == "ec2.nat-gateway":
            for address in r["attributes"].get("NatGatewayAddresses") or []:
                if address.get("AllocationId"):
                    nat_of_eip[address["AllocationId"]] = re.sub(r"^.*?-(?=nat-)", "", name_tag(r) or r["native_id"])
    ctx = {"by_id": {r["id"]: r for r in inventory["resources"]}, "by_native": {r["native_id"]: r for r in inventory["resources"]}, "subnets": subnets, "db_roles": db_roles, "nat_of_eip": nat_of_eip,
           "relationships": inventory.get("relationships", []),
           "prefix": (vpc_names[0].split("-")[0] + "-") if len(vpc_names) == 1 and "-" in vpc_names[0] else None}
    aggregates = defaultdict(list)
    for r in resources:
        a, kind, region = r["attributes"], r["type"], r["region"]
        if kind in {"ec2.vpc", "ec2.subnet"} or (kind in {"ec2.volume", "ec2.transit-gateway-attachment"} and any(r["id"] in v for v in attached.values())):
            continue
        if kind in AGGREGATE:
            where = vpc_group(a.get("VpcId"), region) if a.get("VpcId") else services_group[region]
            aggregates[(kind, where)].append(r["id"])
            continue
        name = name_tag(r) or r["name"]
        if kind == "ec2.instance":
            where = subnet_or_vpc([a.get("SubnetId")], a.get("VpcId"), region)
        elif kind == "ec2.nat-gateway":
            where = subnet_or_vpc([a.get("SubnetId")], a.get("VpcId"), region)
        elif kind == "rds.instance":
            group_subnets = [s.get("SubnetIdentifier") for s in (a.get("DBSubnetGroup") or {}).get("Subnets", []) if isinstance(s, dict)]
            in_az = [s for s in group_subnets if s in subnets and subnets[s]["attributes"].get("AvailabilityZone") == a.get("AvailabilityZone")]
            where = subnet_or_vpc(in_az[:1], (a.get("DBSubnetGroup") or {}).get("VpcId"), region)
        elif kind == "elbv2.load-balancer":
            where = subnet_or_vpc([z.get("SubnetId") for z in a.get("AvailabilityZones", [])], a.get("VpcId"), region)
        elif kind == "ecs.service":
            net = ((a.get("networkConfiguration") or {}).get("awsvpcConfiguration") or {})
            where = subnet_or_vpc(net.get("subnets") or [], None, region)
        elif kind == "eks.cluster":
            vpc_cfg = a.get("resourcesVpcConfig") or {}
            where = subnet_or_vpc(vpc_cfg.get("subnetIds") or [], vpc_cfg.get("vpcId"), region)
        elif kind == "rds.cluster":
            # drawn across the subnets of its DB subnet group (where its instances can run), as the member records them
            member = next((by_native.get(m.get("DBInstanceIdentifier")) for m in a.get("DBClusterMembers", [])), None)
            subnet_group = (member or {}).get("attributes", {}).get("DBSubnetGroup") or {}
            group_subnets = [s.get("SubnetIdentifier") for s in subnet_group.get("Subnets", []) if isinstance(s, dict)]
            where = subnet_or_vpc(group_subnets, subnet_group.get("VpcId"), region) if len([x for x in group_subnets if x in subnets]) > 1 else vpc_group(subnet_group.get("VpcId"), region)
        elif kind in {"ec2.internet-gateway"}:
            where = vpc_group(next((x.get("VpcId") for x in a.get("Attachments", [])), None), region)
        elif kind == "ec2.vpn-gateway":
            where = vpc_group(next((x.get("VpcId") for x in a.get("VpcAttachments") or [] if x.get("State") == "attached"), None), region)
        elif kind == "ec2.transit-gateway-attachment":
            where = vpc_group(a.get("ResourceId"), region)
        elif kind == "ec2.vpc-endpoint":
            where = vpc_group(a.get("VpcId"), region)
            if name == a.get("ServiceName"):
                name = str(name).rsplit(".", 1)[-1]  # com.amazonaws.us-east-1.s3 -> s3
        elif kind == "lambda.function":
            where = subnet_or_vpc((a.get("VpcConfig") or {}).get("SubnetIds") or [], (a.get("VpcConfig") or {}).get("VpcId"), region)
        elif kind == "ecs.cluster":
            where = services_group[region]
        elif kind in {"elasticache.replication-group", "elasticache.cluster"}:
            # in the VPC of its cache nodes' security groups (the replication group itself records no VPC)
            clusters = [r] if kind == "elasticache.cluster" else [ctx["by_native"].get(m) for m in a.get("MemberClusters") or []]
            sgs = [sg.get("SecurityGroupId") for c in clusters if c for sg in c["attributes"].get("SecurityGroups") or []]
            where = vpc_group(next((ctx["by_native"][x]["attributes"].get("VpcId") for x in sgs if x in ctx["by_native"]), None), region)
        else:
            where = services_group[region]
        if str(name).startswith("arn:"):
            name = re.split(r"[:/]", str(name))[-1]  # an SNS topic or other resource known by its ARN: its name
        node_ids = [r["id"]] + attached.get(r["native_id"], [])
        label = f"{TYPE_LABEL.get(kind, kind.split('.')[0].upper())} {name}"
        nodes.append({"id": f"n{len(nodes) + 1}", "label": label, "detail": resource_detail(r, ctx), "service": kind.split(".")[0], "type": kind,
                      "region": region, "group": where, "state": "observed", "resource_ids": node_ids})
    for (kind, where), members in sorted(aggregates.items()):
        nodes.append({"id": f"n{len(nodes) + 1}", "label": f"{AGGREGATE[kind]} × {len(members)}", "detail": aggregate_detail(kind, members, ctx) or "aggregated",
                      "service": kind.split(".")[0], "type": kind, "group": where, "state": "observed", "resource_ids": sorted(members)})
    # IP targets that no ECS service owns are pods (ALB controller) or other VPC workloads: their health records give
    # the IP and AZ, and the IP falls into a subnet CIDR, so they are drawn in those subnets next to the nodes that run
    # them rather than floating at VPC level. ECS-owned target groups are already represented by the service node.
    owned = {lb.get("targetGroupArn") for r in resources if r["type"] == "ecs.service" for lb in r["attributes"].get("loadBalancers") or []}
    networks = []
    for sid, sub in subnets.items():
        try:
            networks.append((ipaddress.ip_network(sub["attributes"].get("CidrBlock", "")), sid))
        except ValueError:
            continue
    pod_edges = []
    for tg in [r for r in resources if r["type"] == "elbv2.target-group" and r["attributes"].get("TargetType") == "ip" and r["native_id"] not in owned]:
        health = ((tg["observations"].get("target_health") or {}).get("data") or {}).get("TargetHealthDescriptions") or []
        placed, states, zones = [], [], set()
        for t in health:
            address = (t.get("Target") or {}).get("Id")
            try:
                ip = ipaddress.ip_address(address)
            except ValueError:
                continue
            placed += [sid for net, sid in networks if ip in net]
            states.append(((t.get("TargetHealth") or {}).get("State")) or "unknown")
            zones.add((t.get("Target") or {}).get("AvailabilityZone") or "")
        if not placed:
            continue
        name = tg["name"]
        kubernetes = name.startswith("k8s-")
        label = (f"Kubernetes pods behind {name}" if kubernetes else f"IP targets of {name}") + f" × {len(health)}"
        healthy = sum(1 for x in states if x == "healthy")
        detail = facts(f"{tg['attributes'].get('Protocol') or 'port'}:{tg['attributes'].get('Port')}", f"{healthy}/{len(health)} healthy",
                       ", ".join(az_short(z) for z in sorted(z for z in zones if z)), "ALB controller" if kubernetes else "")
        node = {"id": f"n{len(nodes) + 1}", "label": label, "detail": detail, "service": "eks" if kubernetes else "elbv2", "type": "elbv2.ip-targets",
                "group": subnet_or_vpc(placed, None, tg["region"]), "state": "observed", "resource_ids": [], "target_group": tg["native_id"]}
        nodes.append(node)
        pod_edges.append((tg["id"], node["id"], tg["evidence_ids"]))
    if stack_keys:
        types = {f"{x['StackName']}/{x['LogicalResourceId']}": x["ResourceType"] for x in scope.get("stack_resources", [])}
        by_type = defaultdict(list)
        for key in sorted(stack_keys):
            by_type[types[key]].append(key)
        region = regions[0]
        for cfn_type, keys in sorted(by_type.items()):
            label = cfn_type.split("::", 1)[1].replace("::", " ")
            nodes.append({"id": f"n{len(nodes) + 1}", "label": f"{label}{' × ' + str(len(keys)) if len(keys) > 1 else ''}",
                          "detail": "declared in " + ", ".join(sorted({k.split("/")[0] for k in keys})), "service": cfn_type.split("::")[1].lower(), "type": cfn_type,
                          "group": services_group[region], "state": "declared", "resource_ids": [], "stack_resources": keys})
    if scope:
        account_for_stack_resources(nodes, groups, resources, scope, services_group, regions[0])
    # Many endpoints in one VPC (an account-wide scope often has twenty or more) are one card: their kinds and services
    # are on it, every resource ID kept.
    endpoints = defaultdict(list)
    for n in nodes:
        if n["type"] == "ec2.vpc-endpoint":
            endpoints[n["group"]].append(n)
    for where, members in endpoints.items():
        if len(members) <= MAX_ENDPOINT_CARDS:
            continue
        rids = sorted(rid for n in members for rid in n["resource_ids"])
        kinds = defaultdict(int)
        for rid in rids:
            kinds[str((ctx["by_id"].get(rid) or {}).get("attributes", {}).get("VpcEndpointType") or "other").lower()] += 1
        nodes[:] = [n for n in nodes if n not in members]
        nodes.append({"id": f"vpce-{where}", "label": f"VPC endpoints × {len(rids)}", "detail": facts(*(f"{k} {v}" for k, v in sorted(kinds.items()))),
                      "service": "ec2", "type": "ec2.vpc-endpoint", "group": where, "state": "observed", "resource_ids": rids})
    index = {rid: n["id"] for n in nodes for rid in n["resource_ids"]}
    for g in groups.values():
        for rid in g["resource_ids"]:
            index.setdefault(rid, g["id"])
    node_ids = {n["id"] for n in nodes}
    edges = {}
    for rel in inventory.get("relationships", []):
        source, target = index.get(rel["source"]), index.get(rel["target"])
        if not source or not target or source == target or rel["relation"] == "contained_in":
            continue
        if source not in node_ids or target not in node_ids:
            continue
        key = (source, target, rel["relation"])
        edge = edges.setdefault(key, {"id": f"edge{len(edges) + 1}", "source": source, "target": target, "label": RELATION_LABEL.get(rel["relation"], rel["relation"].replace("_", " ")),
                                      "state": "observed_configuration", "evidence_ids": []})
        edge["evidence_ids"] = sorted(set(edge["evidence_ids"]) | set(rel["evidence_ids"]))
    for tg_id, node_id, evidence in pod_edges:
        source = index.get(tg_id)
        if source and source in node_ids:
            key = (source, node_id, "registered_target")
            edges.setdefault(key, {"id": f"edge{len(edges) + 1}", "source": source, "target": node_id, "label": "registered target",
                                   "state": "observed_configuration", "evidence_ids": sorted(set(evidence))})
    used = {n["group"] for n in nodes} | {g["parent"] for g in groups.values() if g["parent"]}
    group_list = [g for g in groups.values() if g["id"] in used or g["resource_ids"]]
    graph = {"title": "Current architecture from observed configuration", "eyebrow": context_line(inventory), "subtitle": AS_IS_SUBTITLE,
             "aggregation": "Nodes are placed by recorded subnet, AZ or VPC; aggregate nodes keep every resource ID. Edges are configured relationships, not traffic.",
             "groups": group_list, "nodes": nodes, "edges": list(edges.values())}
    overview = network_overview(resources, routed_public)
    if overview:
        graph["overview"] = overview
    return graph


MAX_ENDPOINT_CARDS = 6   # more VPC endpoints than this in one VPC are drawn as one card


# The network overview: drawn before the VPC views when the scope holds two or more VPCs or a connection between networks.
OVERVIEW_TRIGGERS = ("ec2.vpc-peering", "ec2.transit-gateway", "ec2.vpn-connection", "directconnect.connection")


def network_overview(resources, public):
    """A small graph of the networks and how they connect: a card per VPC (name, CIDR, AZ and subnet counts, internet
    and NAT gateways), a hub per transit gateway, the customer gateways and Direct Connect links, and one connector per
    VPC peering, transit gateway attachment, VPN connection and Direct Connect virtual interface. A peering or attachment
    that no route table of the VPC sends traffic over is dashed (state no_route); a peering to a VPC outside the scope
    ends at an external VPC card. None when the scope holds one VPC and no connection."""
    by_type = defaultdict(list)
    for r in resources:
        by_type[r["type"]].append(r)
    vpcs = {r["native_id"]: r for r in by_type["ec2.vpc"]}
    if len(vpcs) < 2 and not any(by_type[t] for t in OVERVIEW_TRIGGERS):
        return None
    routes, subnets = defaultdict(list), defaultdict(list)
    for table in by_type["ec2.route-table"]:
        routes[table["attributes"].get("VpcId")] += [x for x in table["attributes"].get("Routes") or [] if x.get("State", "active") == "active"]
    for sub in by_type["ec2.subnet"]:
        subnets[sub["attributes"].get("VpcId")].append(sub)
    igw = {x.get("VpcId") for r in by_type["ec2.internet-gateway"] for x in r["attributes"].get("Attachments") or []}
    nat = defaultdict(int)
    for r in by_type["ec2.nat-gateway"]:
        if r["attributes"].get("State", "available") == "available":
            nat[r["attributes"].get("VpcId")] += 1
    groups, nodes, edges, node_of = {}, [], [], {}

    def region_group(region):
        gid = f"ov-region-{region}"
        groups.setdefault(gid, {"id": gid, "label": f"Region {region}", "kind": "region", "parent": None, "resource_ids": []})
        return gid

    def add(key, node):
        node_of[key] = node["id"]
        nodes.append(node)
        return node["id"]

    def edge(source, target, label, state="observed_configuration", ids=()):
        edges.append({"id": f"ov-e{len(edges) + 1}", "source": source, "target": target, "label": label, "state": state, "resource_ids": sorted(ids)})

    def routes_to(vpc, key, value):
        return any(x.get(key) == value for x in routes.get(vpc, []))

    for vid, v in vpcs.items():
        a = v["attributes"]
        subs = subnets.get(vid, [])
        zones = {s["attributes"].get("AvailabilityZone") for s in subs} - {None}
        exposed = sum(1 for s in subs if s["native_id"] in public)
        detail = facts(a.get("CidrBlock"), f"{len(zones)} AZ" if zones else "",
                       f"{len(subs)} subnets" + (f" ({exposed} public)" if exposed else "") if subs else "no subnets",
                       "IGW" if vid in igw else "", f"NAT ×{nat[vid]}" if nat.get(vid) else "", vid)
        label = f"VPC {name_tag(v)}" if name_tag(v) else "Default VPC" if a.get("IsDefault") else f"VPC {vid}"
        add(vid, {"id": f"ov-{vid}", "label": label, "detail": detail, "detail_lines": 3, "service": "vpc", "type": "ec2.vpc",
                  "group": region_group(v["region"]), "state": "observed", "resource_ids": [v["id"]]})

    def vpc_node(vid, info, region):
        """The card of a VPC in the scope, or an external card for one outside it (another account or region)."""
        if vid in node_of:
            return node_of[vid]
        where = " · ".join(x for x in (f"account {info.get('OwnerId')}" if info.get("OwnerId") else "", info.get("Region") or "") if x)
        return add(vid, {"id": f"ov-{vid}", "label": f"VPC {vid}", "detail": facts(info.get("CidrBlock"), where or "outside the scope"), "service": "vpc",
                         "type": "ec2.vpc", "external": True, "state": "observed", "resource_ids": []})

    for pcx in by_type["ec2.vpc-peering"]:
        a = pcx["attributes"]
        if ((a.get("Status") or {}).get("Code") or "active") not in {"active", "provisioning", "pending-acceptance"}:
            continue
        req, acc = a.get("RequesterVpcInfo") or {}, a.get("AccepterVpcInfo") or {}
        source, target = vpc_node(req.get("VpcId"), req, pcx["region"]), vpc_node(acc.get("VpcId"), acc, pcx["region"])
        sides = [vid for vid in (req.get("VpcId"), acc.get("VpcId")) if vid in vpcs]
        routed = [vid for vid in sides if routes_to(vid, "VpcPeeringConnectionId", pcx["native_id"])]
        state = "observed_configuration" if routed else "no_route"
        label = "peering" if len(routed) == len(sides) else "peering, one-way routes" if routed else "peering, no route"
        edge(source, target, label, state, [pcx["id"]])
    tgw_ids = {}
    for tgw in by_type["ec2.transit-gateway"]:
        a, o = tgw["attributes"], tgw["attributes"].get("Options") or {}
        shared = o.get("DefaultRouteTableAssociation") == "enable" and o.get("DefaultRouteTablePropagation") == "enable"
        tgw_ids[tgw["native_id"]] = add(tgw["native_id"], {
            "id": f"ov-{tgw['native_id']}", "label": f"Transit gateway {name_tag(tgw) or ''}".strip(), "service": "ec2", "type": "ec2.transit-gateway",
            "detail": facts(f"ASN {o.get('AmazonSideAsn')}" if o.get("AmazonSideAsn") else "", "default route table shared" if shared else "", tgw["native_id"]),
            "group": region_group(tgw["region"]), "state": "observed", "resource_ids": [tgw["id"]]})
    attachments = [r for r in by_type["ec2.transit-gateway-attachment"] if (r["attributes"].get("State") or "available") in {"available", "pending", "modifying"}]
    linked = set()
    for att in attachments:
        a = att["attributes"]
        hub = tgw_ids.get(a.get("TransitGatewayId"))
        if not hub or a.get("ResourceType") != "vpc":
            continue
        vid = a.get("ResourceId")
        source = vpc_node(vid, {"OwnerId": a.get("ResourceOwnerId")}, att["region"])
        linked.add((vid, a.get("TransitGatewayId")))
        routed = vid not in vpcs or routes_to(vid, "TransitGatewayId", a.get("TransitGatewayId"))
        edge(source, hub, "attachment" if routed else "attachment, no route", "observed_configuration" if routed else "no_route", [att["id"]])
    for vid in vpcs:  # without the attachments listed (an older inventory), a route to a transit gateway still shows the link
        for tid in sorted({x.get("TransitGatewayId") for x in routes.get(vid, []) if x.get("TransitGatewayId")}):
            if tid in tgw_ids and (vid, tid) not in linked:
                linked.add((vid, tid))
                edge(node_of[vid], tgw_ids[tid], "route to TGW")
    vgw_vpc = {r["native_id"]: next((x.get("VpcId") for x in r["attributes"].get("VpcAttachments") or [] if x.get("State") == "attached"), None)
               for r in by_type["ec2.vpn-gateway"]}
    cgws = {r["native_id"]: r for r in by_type["ec2.customer-gateway"]}
    for vpn in by_type["ec2.vpn-connection"]:
        a = vpn["attributes"]
        if a.get("State") in {"deleted", "deleting"}:
            continue
        cid = a.get("CustomerGatewayId")
        cgw = cgws.get(cid)
        tunnels = a.get("VgwTelemetry") or []
        up = sum(1 for t in tunnels if t.get("Status") == "UP")
        if cid not in node_of:
            info = (cgw or {}).get("attributes") or {}
            add(cid, {"id": f"ov-{cid}", "label": f"Customer gateway {(name_tag(cgw) if cgw else None) or ''}".strip(), "service": "vpn", "type": "ec2.customer-gateway",
                      "detail": facts(info.get("IpAddress"), f"ASN {info.get('BgpAsn')}" if info.get("BgpAsn") else "", cid), "external": True, "state": "observed",
                      "resource_ids": [cgw["id"]] if cgw else []})
        end = tgw_ids.get(a.get("TransitGatewayId")) or node_of.get(vgw_vpc.get(a.get("VpnGatewayId")))
        if end:
            edge(end, node_of[cid], f"VPN {up}/{len(tunnels)} tunnels up" if tunnels else "VPN", "observed_configuration" if up or not tunnels else "no_route", [vpn["id"]])
    dxgws = {}
    for gw in by_type["directconnect.gateway"]:
        if gw["native_id"] in dxgws:
            continue  # the same global gateway listed in every region
        dxgws[gw["native_id"]] = add(gw["native_id"], {
            "id": f"ov-{gw['native_id']}", "label": f"Direct Connect gateway {gw['attributes'].get('directConnectGatewayName') or ''}".strip(), "service": "directconnect",
            "type": "directconnect.gateway", "detail": facts(f"ASN {gw['attributes'].get('amazonSideAsn')}" if gw["attributes"].get("amazonSideAsn") else "", gw["native_id"]),
            "state": "observed", "resource_ids": [gw["id"]]})
    for att in attachments:
        a = att["attributes"]
        if a.get("ResourceType") == "direct-connect-gateway" and a.get("ResourceId") in dxgws and a.get("TransitGatewayId") in tgw_ids:
            edge(dxgws[a["ResourceId"]], tgw_ids[a["TransitGatewayId"]], "DX attachment", ids=[att["id"]])
    connections = {}
    for c in by_type["directconnect.connection"]:
        a = c["attributes"]
        if c["native_id"] in connections:
            continue
        connections[c["native_id"]] = add(c["native_id"], {
            "id": f"ov-{c['native_id']}", "label": f"Direct Connect {a.get('connectionName') or ''}".strip(), "service": "directconnect", "type": "directconnect.connection",
            "detail": facts(a.get("location"), a.get("bandwidth"), a.get("connectionState")), "external": True, "state": "observed", "resource_ids": [c["id"]]})
    seen = set()
    for vif in by_type["directconnect.virtual-interface"]:
        a = vif["attributes"]
        if vif["native_id"] in seen or a.get("connectionId") not in connections:
            continue
        seen.add(vif["native_id"])
        end = dxgws.get(a.get("directConnectGatewayId")) or node_of.get(vgw_vpc.get(a.get("virtualGatewayId")))
        if end:
            edge(connections[a["connectionId"]], end, f"{a.get('virtualInterfaceType') or ''} VIF".strip(),
                 "observed_configuration" if a.get("virtualInterfaceState") in {None, "available"} else "no_route", [vif["id"]])
    if len(nodes) < 2:
        return None
    return {"title": "Network overview", "groups": list(groups.values()), "nodes": nodes, "edges": edges}


AS_IS_SUBTITLE = ("Placement from the inventory (observed configuration); solid connectors are configured relationships, "
                  "dashed ones are declared in templates or source only.")


def context_line(inventory):
    """The eyebrow over the title: current state, account, regions and the collection date of the snapshot."""
    run = str(inventory.get("run_id") or "")
    date = f"{run[:4]}-{run[4:6]}-{run[6:8]}" if re.match(r"^\d{8}", run) else ""
    regions = ", ".join(inventory.get("regions") or [])
    return " · ".join(x for x in ("Current state (as-is)", f"account {inventory['account_id']}" if inventory.get("account_id") else "", regions,
                                  "read-only", f"collected {date}" if date else "") if x)


def annotate_context(graph, inventory):
    """An edited graph keeps its own eyebrow; one without gets the snapshot's (account, regions, date). Subnet groups
    take their public flag from the route tables (a subnet routed to an internet gateway is public), and the
    "Public subnet" / "Private subnet" word of their default label follows it."""
    graph.setdefault("eyebrow", context_line(inventory))
    routed, known = public_subnets(inventory)
    if not known:
        return graph
    natives = {r["native_id"] for r in inventory.get("resources", []) if r.get("type") == "ec2.subnet"}
    for g in graph.get("groups", []):
        if (g.get("kind") or "") != "subnet" or g["id"] not in natives:
            continue
        public = g["id"] in routed
        g["public"] = public
        label = str(g.get("label") or "")
        for wrong, right in (("Private subnet ", "Public subnet "), ("Public subnet ", "Private subnet ")):
            if label.startswith(wrong) and (right == "Public subnet ") == public:
                g["label"] = right + label[len(wrong):]
    return graph


# Review rules whose failure means one component carries the workload alone; at MEDIUM severity or above it is drawn
# as a single point of failure (an administration host at LOW is not).
SPOF_RULES = {"EC2_SINGLE_INSTANCE_NO_ASG", "AURORA_SINGLE_INSTANCE", "ELASTICACHE_MULTI_AZ", "RDS_RESILIENCE"}
SEVERITY_RANK = {"INFO": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}


def annotate_spof(graph, findings, inventory):
    """Mark the single points of failure the review found (findings.json): `spof` is the short caption drawn under
    the dashed red ring ("SPOF: single instance, no ASG (1a)"), `spof_findings` the finding ids. A single Aurora writer
    is marked on the writer instance when it is drawn on its own (its card sits in the zone an outage would stop).
    A node an agent already marked keeps its caption. Returns the number of nodes marked."""
    by_id = {r["id"]: r for r in inventory.get("resources", [])}
    by_ref = {}
    for r in inventory.get("resources", []):
        for key in ("ARN", "Arn", "DBClusterArn", "DBInstanceArn", "ReplicationGroupId"):
            value = (r.get("attributes") or {}).get(key)
            if isinstance(value, str):
                by_ref.setdefault(value, r["id"])
        by_ref.setdefault(r.get("native_id"), r["id"])
    node_of = {rid: n for n in graph["nodes"] for rid in n.get("resource_ids") or []}
    marked = 0
    for c in (findings or {}).get("checks", []):
        if c.get("rule_id") not in SPOF_RULES or c.get("status") not in {"FAIL", "WARN"} or SEVERITY_RANK.get(str(c.get("severity")).upper(), 0) < 2:
            continue
        rid = c.get("resource_id") if c.get("resource_id") in by_id else by_ref.get(c.get("target"))
        r = by_id.get(rid)
        if r is None:
            continue
        a, rule, where = r.get("attributes") or {}, c["rule_id"], rid
        if rule == "EC2_SINGLE_INSTANCE_NO_ASG":
            caption = f"SPOF: single instance, no ASG ({az_short((a.get('Placement') or {}).get('AvailabilityZone'))})"
        elif rule == "AURORA_SINGLE_INSTANCE":
            writer = next((m.get("DBInstanceIdentifier") for m in a.get("DBClusterMembers") or [] if m.get("IsClusterWriter")), None)
            instance = by_id.get(by_ref.get(writer)) if writer else None
            zone = az_short((instance or {}).get("attributes", {}).get("AvailabilityZone"))
            caption = "SPOF: single writer, no reader" + (f" ({zone})" if zone else "")
            if instance and instance["id"] in node_of:
                where = instance["id"]
        elif rule == "ELASTICACHE_MULTI_AZ":
            zones = sorted({az_short(m.get("PreferredAvailabilityZone")) for g in a.get("NodeGroups") or [] for m in g.get("NodeGroupMembers") or [] if m.get("PreferredAvailabilityZone")})
            single = len(a.get("MemberClusters") or []) == 1
            caption = ("SPOF: single cache node" if single else "SPOF: no Multi-AZ failover") + (f" ({', '.join(zones)})" if zones else "")
        else:
            caption = f"SPOF: single-AZ DB instance ({az_short(a.get('AvailabilityZone'))})"
        node = node_of.get(where) or node_of.get(rid)
        if node is None:
            continue
        node.setdefault("spof_findings", [])
        if c.get("id") and c["id"] not in node["spof_findings"]:
            node["spof_findings"].append(c["id"])
        if not node.get("spof"):
            node["spof"] = caption.replace(" ()", "")
            marked += 1
    return marked


# Grouping resources a drawing shows by name and id: on a security group frame, a target group or an Auto Scaling group
# container, and on a route-table chip. annotate_members() writes these from the inventory into the graph.
MEMBER_KINDS = {"ec2.security-group", "elbv2.target-group", "autoscaling.group", "ec2.route-table"}
CFN_SUFFIX = re.compile(r"-[A-Za-z0-9]{12,13}$")  # the random tail CloudFormation appends to generated names


def member_info(r):
    """Name, id and one technical detail of a grouping resource, as the drawing shows them."""
    a, kind = r["attributes"], r["type"]
    if kind == "ec2.security-group":
        name, detail = a.get("GroupName") or r["name"], ""
    elif kind == "elbv2.target-group":
        name = a.get("TargetGroupName") or r["name"]
        detail = " · ".join(x for x in (f"{a.get('Protocol')}:{a.get('Port')}" if a.get("Port") else "", a.get("TargetType") or "") if x)
    elif kind == "autoscaling.group":
        name = a.get("AutoScalingGroupName") or r["name"]
        detail = f"min {a.get('MinSize')} · max {a.get('MaxSize')}" if a.get("MaxSize") is not None else ""
    else:
        name, detail = name_tag(r) or r["name"], ""
    name = str(name or r["native_id"])
    short = CFN_SUFFIX.sub("", name) if re.search(r"[A-Z]", name[-13:]) and re.search(r"\d", name[-13:]) else name
    return {"id": r["id"], "native_id": r["native_id"], "name": short, "detail": detail}


def annotate_members(graph, inventory):
    """Name and id of every security group, target group, Auto Scaling group and route table a node stands for
    (`members`), and on each edge to or from such a node the ones it concerns (`target_resources` /
    `source_resources`, from the inventory's relationships in either direction). The renderer labels frames and
    containers with them; nothing else changes."""
    by_id = {r["id"]: r for r in inventory["resources"]}
    by_native = {r["native_id"]: r for r in inventory["resources"]}
    nodes = {n["id"]: n for n in graph["nodes"]}
    for n in graph["nodes"]:
        if n.get("type") in MEMBER_KINDS:
            members = [member_info(by_id[x]) for x in n.get("resource_ids") or [] if x in by_id and by_id[x]["type"] == n["type"]]
            if members:
                n["members"] = members
    links = defaultdict(set)
    for rel in inventory.get("relationships", []):
        if rel.get("relation") != "contained_in":
            links[rel["source"]].add(rel["target"]); links[rel["target"]].add(rel["source"])
    for e in graph["edges"]:
        for end, other, key in (("target", "source", "target_resources"), ("source", "target", "source_resources")):
            grouping, peer = nodes.get(e[end]), nodes.get(e[other])
            if not grouping or not peer or not grouping.get("members"):
                continue
            mine = {m["id"] for m in grouping["members"]}
            peers = set(peer.get("resource_ids") or [])
            if peer.get("target_group") in by_native:
                peers.add(by_native[peer["target_group"]]["id"])
            hit = sorted((peers & mine) | {x for p in peers for x in links.get(p, ()) if x in mine})
            if hit:
                e[key] = hit
    return graph


IDENTITY_TYPES = {"AWS::IAM::Role", "AWS::IAM::ManagedPolicy", "AWS::IAM::Policy", "AWS::IAM::InstanceProfile", "AWS::IAM::User", "AWS::IAM::Group"}


def account_for_stack_resources(nodes, groups, resources, scope, services_group, region):
    """Every CloudFormation resource of the workload ends up attached to a node: identities become one aggregate node,
    sub-resources (task definitions, listeners, routes, subnet groups, EKS add-ons...) are recorded on the node of the
    parent they configure. The audit then reports which stack resources, if any, no node accounts for."""
    # (identifier, inventory type) -> resource id. Both an ECS and an EKS cluster can be called "shopnow", so a
    # CloudFormation type only matches inventory records of the same service.
    by_native = defaultdict(list)
    for r in resources:
        keys = [r["native_id"]] + [r["attributes"][k] for k in ("Arn", "FunctionArn", "TopicArn", "QueueArn", "RepositoryArn", "LoadBalancerArn",
                                                              "TargetGroupArn", "DBClusterArn", "PublicIp") if isinstance(r["attributes"].get(k), str)]
        for k in keys:
            by_native[k].append(r)
    service_of = {"ElasticLoadBalancingV2": "elbv2", "ElasticLoadBalancing": "elb", "Logs": "logs", "SecretsManager": "secretsmanager", "ElastiCache": "elasticache"}

    def resolve(phys, cfn):
        service = cfn.split("::")[1] if cfn.count("::") == 2 else ""
        prefix = service_of.get(service, service.lower()) + "."
        candidates = list(by_native.get(phys, []))
        if phys and len(phys) > 6:  # names inside ARNs: cluster/shopnow, repository/x, function:name
            candidates += [r for k, rs in by_native.items() if k.endswith("/" + phys) or k.endswith(":" + phys) for r in rs]
        typed = [r for r in candidates if r["type"].startswith(prefix)]
        chosen = typed or ([] if service else candidates)
        return chosen[0]["id"] if chosen else None
    node_of = {rid: n for n in nodes for rid in n["resource_ids"]}
    resources_by_id = {r["id"]: r for r in resources}
    node_by_type = defaultdict(list)
    for n in nodes:
        node_by_type[n["type"]].append(n)
    accounted = {k for n in nodes for k in n.get("stack_resources", [])}
    identities = []

    def attach(node, key):
        node.setdefault("stack_resources", [])
        if key not in node["stack_resources"]:
            node["stack_resources"].append(key)
        accounted.add(key)

    def find(predicate, kinds):
        for kind in kinds:
            for n in node_by_type.get(kind, []):
                if predicate(n):
                    return n
        return None

    for item in scope.get("stack_resources", []):
        key, cfn, phys = f"{item['StackName']}/{item['LogicalResourceId']}", item.get("ResourceType", ""), str(item.get("PhysicalResourceId") or "")
        if key in accounted:
            continue
        rid = resolve(phys, cfn)
        if rid and rid in node_of:
            attach(node_of[rid], key)
            continue
        if cfn in IDENTITY_TYPES:
            identities.append((key, cfn))
            continue
        owner = None
        if cfn in {"AWS::ECS::TaskDefinition"}:
            family = phys.rsplit(":", 1)[0]
            owner = find(lambda n: any(str(resources_by_id[r]["attributes"].get("taskDefinition", "")).startswith(family) for r in n["resource_ids"]), ["ecs.service"])
        elif cfn.startswith("AWS::ElasticLoadBalancingV2::Listener"):
            parts = phys.split(":listener")[-1].split("/")  # /app/<name>/<lb-id>/<listener-id>[/<rule-id>]
            lb_key = "/".join(parts[1:4]) if len(parts) >= 4 else None
            owner = find(lambda n: lb_key and any(lb_key in r for r in n["resource_ids"]), ["elbv2.load-balancer"])
        elif cfn in {"AWS::EC2::Route", "AWS::EC2::SubnetRouteTableAssociation"}:
            rtb = phys.split("|")[0] if cfn == "AWS::EC2::Route" else None
            owner = find(lambda n: rtb is None or any(rtb in r for r in n["resource_ids"]), ["ec2.route-table"])
        elif cfn == "AWS::EC2::VPCGatewayAttachment":
            owner = find(lambda n: True, ["ec2.internet-gateway"])
        elif cfn in {"AWS::RDS::DBSubnetGroup", "AWS::RDS::DBClusterParameterGroup", "AWS::RDS::DBParameterGroup"}:
            owner = find(lambda n: True, ["rds.cluster", "rds.instance"])
        elif cfn.startswith("AWS::ElastiCache::"):
            owner = find(lambda n: True, ["elasticache.replication-group", "elasticache.cluster", "AWS::ElastiCache::ReplicationGroup", "AWS::ElastiCache::CacheCluster"])
        elif cfn.startswith("AWS::EKS::") or cfn == "AWS::EC2::LaunchTemplate":
            # Addon/PodIdentityAssociation ids start with the cluster name; AccessEntry ids end with it (principal|cluster).
            parts = phys.split("|") if "|" in phys else []
            cluster = (parts[-1] if cfn == "AWS::EKS::AccessEntry" else parts[0]) if parts else None
            owner = find(lambda n: cluster is None or any(cluster in r or cluster in n["label"] for r in n["resource_ids"] + [n["label"]]), ["eks.cluster"])
        elif cfn in {"AWS::Logs::LogGroup", "AWS::CloudWatch::Alarm", "AWS::Events::Rule", "AWS::SNS::Subscription", "AWS::Lambda::Permission", "AWS::SQS::QueuePolicy", "AWS::S3::BucketPolicy"}:
            owner = find(lambda n: True, [{"AWS::Logs::LogGroup": "logs.group", "AWS::CloudWatch::Alarm": "cloudwatch.alarm", "AWS::Events::Rule": "events.rule"}.get(cfn, "")])
        if owner is not None:
            attach(owner, key)
    if identities:
        counts = defaultdict(int)
        for _, cfn in identities:
            counts[cfn.split("::")[-1]] += 1
        label = "IAM " + " · ".join(f"{k.lower()}s × {v}" if v > 1 else k.lower() for k, v in sorted(counts.items()))
        nodes.append({"id": f"n{len(nodes) + 1}", "label": label, "detail": "identities declared by the stacks; judged in the IAM findings, not drawn as architecture",
                      "service": "iam", "type": "AWS::IAM::Role", "group": services_group[region], "state": "declared", "resource_ids": [],
                      "stack_resources": [k for k, _ in identities]})


def validate_graph(graph):
    if graph.get("overview"):
        if not isinstance(graph["overview"], dict) or not graph["overview"].get("nodes"):
            raise ValueError("overview must be a graph with nodes")
        validate_graph(dict(graph["overview"], overview=None))
    groups = {g["id"]: g for g in graph.get("groups", [])}
    ids = [n["id"] for n in graph["nodes"]]
    edge_ids = [e["id"] for e in graph["edges"]]
    if len(ids) != len(set(ids)) or len(edge_ids) != len(set(edge_ids)) or set(ids) & set(groups):
        raise ValueError("duplicate graph IDs")
    if not ids:
        raise ValueError("no observed nodes; document an empty scope instead of inventing architecture")
    for g in groups.values():
        if g.get("parent") and g["parent"] not in groups:
            raise ValueError(f"group {g['id']} has unknown parent")
    for node in graph["nodes"]:
        if node.get("group") and node["group"] not in groups:
            raise ValueError(f"node {node['id']} is in unknown group")
    for edge in graph["edges"]:
        if edge["source"] not in ids or edge["target"] not in ids:
            raise ValueError("dangling graph edge")
    texts = [("title", graph.get("title", "")), ("subtitle", graph.get("subtitle", ""))]
    texts += [(f"group {g['id']} label", g.get("label", "")) for g in groups.values()]
    texts += [(f"node {n['id']} {k}", n.get(k, "")) for n in graph["nodes"] for k in ("label", "detail")]
    texts += [(f"edge {e['id']} label", e.get("label", "")) for e in graph["edges"]]
    language = english_errors(texts)
    if language:
        raise ValueError(language[0] + f" ({len(language)} label(s); the report's diagrams are translated with the report)")


def coverage(graph, inventory, scope):
    """Which required resources, stack resources and placement groups the graph leaves out."""
    ids, stack_keys = required(inventory, scope)
    by_id = {r["id"]: r for r in inventory["resources"]}
    drawn = {rid for n in graph["nodes"] for rid in n.get("resource_ids", [])} | {rid for g in graph.get("groups", []) for rid in g.get("resource_ids", [])}
    drawn_stack = {k for n in graph["nodes"] for k in n.get("stack_resources", [])}
    group_kind = {rid: g.get("kind") for g in graph.get("groups", []) for rid in g.get("resource_ids", [])}
    missing = sorted(ids - drawn)
    not_group = sorted(i for i in ids if by_id[i]["type"] in {"ec2.subnet", "ec2.vpc"}
                       and group_kind.get(i) != ("subnet" if by_id[i]["type"] == "ec2.subnet" else "vpc"))
    azs = {by_id[i]["attributes"].get("AvailabilityZone") for i in ids if by_id[i]["type"] == "ec2.subnet"}
    drawn_azs = {g.get("az") or g["label"].split()[-1] for g in graph.get("groups", []) if g.get("kind") == "az"}
    by_type = defaultdict(int)
    for i in missing:
        by_type[by_id[i]["type"]] += 1
    all_stack = {f"{x['StackName']}/{x['LogicalResourceId']}": x.get("ResourceType") for x in (scope or {}).get("stack_resources", [])}
    physical_drawn = {r["native_id"] for rid in drawn for r in [by_id.get(rid)] if r}
    unaccounted = sorted(k for k, t in all_stack.items() if k not in drawn_stack
                         and not any(x.get("PhysicalResourceId") in physical_drawn for x in scope.get("stack_resources", []) if f"{x['StackName']}/{x['LogicalResourceId']}" == k))
    return {"status": "pass" if not (missing or not_group or (azs - drawn_azs) or (stack_keys - drawn_stack)) else "fail",
            "required_resources": len(ids), "missing_resources": missing, "missing_by_type": dict(by_type),
            "subnets_or_vpcs_not_drawn_as_groups": not_group, "missing_availability_zones": sorted(a for a in azs - drawn_azs if a),
            "required_stack_resources": len(stack_keys), "missing_stack_resources": sorted(stack_keys - drawn_stack),
            "stack_resources_total": len(all_stack), "stack_resources_unaccounted": unaccounted,
            "note": "unaccounted stack resources are informational: every architectural type must be drawn (missing_stack_resources); "
                    "identities and sub-resources are attached to the node they configure and listed here when no node claims them"}


def to_d2(graph):
    validate_graph(graph)
    groups = {g["id"]: g for g in graph.get("groups", [])}

    def path(gid):
        parts = []
        while gid:
            parts.append(gid.replace(".", "_"))
            gid = groups[gid].get("parent")
        return ".".join(reversed(parts))
    lines = ["direction: right", ""]
    for gid in sorted(groups, key=lambda g: path(g).count(".")):
        lines.append(f"{path(gid)}: {json.dumps(groups[gid]['label'], ensure_ascii=False)}")
    node_path = {}
    for node in graph["nodes"]:
        prefix = path(node["group"]) + "." if node.get("group") else ""
        node_path[node["id"]] = prefix + node["id"]
        label = node["label"] + (f"\n{node['detail']}" if node.get("detail") else "")
        lines.append(f"{node_path[node['id']]}: {json.dumps(label, ensure_ascii=False)}")
    for edge in graph["edges"]:
        lines.append(f"{node_path[edge['source']]} -> {node_path[edge['target']]}: {json.dumps(edge.get('label', ''), ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


def audit(graph, svg, inventory=None, scope=None, require_coverage=True):
    """Id correspondence between the graph and the final SVG, plus coverage of the inventory when one is given. Without an
    inventory the audit fails unless `require_coverage` is False (a specialist's focused drawing has no inventory to cover)."""
    validate_graph(graph)
    elements = scan_svg(svg.read_text(encoding="utf-8"))
    expected = {"node": {n["id"] for n in graph["nodes"]}, "group": {g["id"] for g in graph.get("groups", [])},
                "edge": {e["id"] for e in graph["edges"]}}
    actual = {kind: [attrs[f"data-{kind}-id"] for _, attrs in elements if f"data-{kind}-id" in attrs] for kind in expected}
    result = {"status": "pass", "visual_inspection": "required", "semantic_inspection": "required",
              "note": "ID correspondence does not prove correct labels, icons, geometry or semantics."}
    for kind, wanted in expected.items():
        result[f"missing_{kind}s"] = sorted(wanted - set(actual[kind]))
        result[f"extra_{kind}s"] = sorted(set(actual[kind]) - wanted)
        if result[f"missing_{kind}s"] or result[f"extra_{kind}s"] or len(actual[kind]) != len(set(actual[kind])):
            result["status"] = "fail"
    if inventory is not None:
        result["coverage"] = coverage(graph, inventory, scope)
        if result["coverage"]["status"] != "pass":
            result["status"] = "fail"
    else:
        result["coverage"] = {"status": "not_checked", "reason": "pass --inventory (and --scope) to check that nothing collected is left out"}
        if require_coverage:
            result["status"] = "fail"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--graph", type=Path)
    source.add_argument("--audit-graph", type=Path)
    source.add_argument("--from-inventory", action="store_true", help="build the graph from --inventory")
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--scope", type=Path, help="scope-resources.json; default: next to the inventory")
    parser.add_argument("--audit-svg", type=Path)
    parser.add_argument("--findings", type=Path, help="the review's findings.json, for single points of failure on the current-state drawing; "
                                                     "default: findings.json beside the --output folder (04-review/findings.json), with --inventory only")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--name", default="as-is")
    parser.add_argument("--title", help="title drawn on the AWS diagram; default: the graph's title or the name")
    parser.add_argument("--note", default="Arrows are configured paths, not measured traffic.", help="one line under the legend")
    parser.add_argument("--icons", type=Path, help="aws-icons folder of the aws-diagram-design skill; default: found beside this skill or in the client's skills folder")
    parser.add_argument("--language", default="en")
    parser.add_argument("--d2", action="store_true", help="also write the D2 source and render it when d2 is installed (structural cross-check)")
    parser.add_argument("--no-draw", action="store_true", help="build and check the graph only")
    argv = sys.argv[1:]
    if "--inventory" in argv and not any(a in argv for a in ("--graph", "--audit-graph", "--from-inventory")):
        argv = ["--from-inventory"] + argv  # backward compatible: --inventory alone builds the graph
    args = parser.parse_args(argv)
    if Path(args.name).name != args.name or args.name in {".", ".."}:
        parser.error("name must be a filename stem")
    try:
        args.output.mkdir(parents=True, exist_ok=True)
        inventory = json.loads(args.inventory.read_text(encoding="utf-8")) if args.inventory else None
        scope = load_scope(args.scope or (args.inventory.parent / "scope-resources.json" if args.inventory else None))
        if args.audit_graph:
            if not args.audit_svg:
                parser.error("--audit-svg is required")
            result = audit(json.loads(args.audit_graph.read_text(encoding="utf-8")), args.audit_svg, inventory, scope)
            (args.output / "diagram-audit.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({k: result[k] for k in ("status",)} | {"coverage": result["coverage"]["status"],
                             "missing": len(result["coverage"].get("missing_resources", [])) if isinstance(result["coverage"], dict) else None}))
            return 0 if result["status"] == "pass" else 1
        if args.from_inventory:
            if inventory is None:
                parser.error("--inventory is required")
            graph = graph_from_inventory(inventory, scope)
        else:
            graph = json.loads(args.graph.read_text(encoding="utf-8"))
        validate_graph(graph)
        if inventory is not None:
            annotate_members(graph, inventory)
            annotate_context(graph, inventory)
            found = args.findings or (args.output.parent / "findings.json")
            if found.is_file():
                annotate_spof(graph, json.loads(found.read_text(encoding="utf-8")), inventory)
            elif args.findings:
                parser.error(f"--findings {args.findings} not found")
        check = coverage(graph, inventory, scope) if inventory is not None else {"status": "not_checked"}
        (args.output / "diagram-graph.json").write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result = {"coverage": check}
        if args.d2:
            source_text = to_d2(graph)
            source_path = args.output / f"{args.name}.d2"
            svg_path = args.output / f"{args.name}.d2.svg"
            source_path.write_text(source_text, encoding="utf-8")
            if not shutil.which("d2"):
                d2 = {"status": "not_rendered", "reason": "d2_missing", "source": source_path.name}
            else:
                # d2 from PATH (the same resolution which() just performed); both paths are files this run wrote under --output
                process = subprocess.run(["d2", "--layout", "elk", str(source_path), str(svg_path)], capture_output=True, text=True, timeout=120)  # nosec B603 B607
                d2 = {"status": "rendered" if process.returncode == 0 and svg_path.exists() else "failed",
                      "exit_code": process.returncode, "source": source_path.name, "svg": svg_path.name,
                      "source_sha256": hashlib.sha256(source_text.encode()).hexdigest()}
                if d2["status"] == "rendered":
                    scan_svg(svg_path.read_text(encoding="utf-8"))
                    d2["svg_sha256"] = hashlib.sha256(svg_path.read_bytes()).hexdigest()
                else:
                    d2["error"] = process.stderr[-2000:]
            d2["coverage"] = check
            (args.output / "d2-render.json").write_text(json.dumps(d2, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            result["d2"] = d2["status"]
        if check["status"] == "fail":
            print("Graph leaves collected resources out: " + json.dumps({k: check[k] for k in check if k.startswith("missing") and check[k]})[:1500], file=sys.stderr)
            result["status"] = "incomplete"
            print(json.dumps(result | {"coverage": check["status"]}, ensure_ascii=False))
            return 1
        if args.no_draw:
            result["status"] = "graph_only"
            print(json.dumps(result | {"coverage": check["status"]}, ensure_ascii=False))
            return 0
        roots = aws_diagram.icon_roots(args.icons)
        qa = aws_diagram.render(graph, args.output, args.name, args.title, args.note, roots[0] if roots else None, args.language)
        svg_final = args.output / qa["files"]["svg"]
        audit_result = audit(graph, svg_final, inventory, scope, require_coverage=inventory is not None)
        audit_result["geometry"] = {"status": qa["status"], "file": "diagram-qa.json"}
        audit_result["visual_inspection"] = "geometry checked by aws_diagram.py; look at the drawing when a reader will" if qa["status"] == "pass" else "required"
        audit_result["svg_sha256"] = hashlib.sha256(svg_final.read_bytes()).hexdigest()
        (args.output / "diagram-audit.json").write_text(json.dumps(audit_result, indent=2) + "\n", encoding="utf-8")
        result.update({"status": "drawn" if qa["status"] == "pass" and audit_result["status"] == "pass" else "failed", "svg": qa["files"]["svg"], "html": qa["files"]["html"],
                       "icons": qa["checks"]["icons"]["status"], "size": qa["size"], "audit": audit_result["status"], "geometry": qa["status"]})
        print(json.dumps(result | {"coverage": check["status"]}, ensure_ascii=False))
        return 0 if result["status"] == "drawn" else 1
    except (ValueError, KeyError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Diagram stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
