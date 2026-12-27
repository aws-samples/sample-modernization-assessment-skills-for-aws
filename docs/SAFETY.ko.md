# 안전 장치

[English](SAFETY.md) · **한국어**

평가는 AWS에 대해 읽기 전용으로 동작합니다. 어떤 경우에도 지켜지는 통제는 [README](../README.ko.md#권한)에서 설명하는
읽기 전용 역할입니다. 이 페이지에서는 툴킷이 그 위에 더하는 확인 절차를 설명합니다.

## 훅

`moda-skill config --harness <client>`는 읽기 전용 가드(셸 명령, 파일 편집, Kiro CLI에서는 `use_aws` 도구에 적용)와
진행 확인 훅을 클라이언트에 등록합니다(`.kiro/hooks/moda-skill.json`, `.claude/settings.json` 또는 `.codex/hooks.json`).
`--no-hooks`를 지정하면 등록하지 않습니다. 각 클라이언트는 프로젝트 훅을 신뢰할지 한 번 묻습니다. Kiro CLI는
워크스페이스 신뢰, Claude Code는 세션 시작 시 승인, Codex는 `/hooks`에서 `t`입니다.

**가드가 동작할 때만 실행을 시작합니다.** 가드는 `start`와 `resume`이 실행하는 preflight 명령을 검사할 때
`.moda/guard-seen.json`에 동작 기록을 남깁니다. 최근 2분 안의 기록이 없으면 preflight가 실행을 멈춥니다(종료 코드 5).
훅이 등록되지 않았거나, 신뢰하지 않았거나, 클라이언트에서 꺼진 경우입니다. 훅을 신뢰하고 클라이언트를 다시 시작해
주세요. 훅을 쓸 수 없는 환경이면 `allow-no-guard "<reason>"`로 시작합니다. 이유는 `.moda/no-guard.json`에 기록되고,
마지막 메시지에 가드 없이 실행했다고 나오며, 이때 남는 통제는 읽기 전용 역할뿐입니다.

**읽기 전용 가드.** 모든 `aws` 명령을 실행 전에 검사합니다.

- describe, list, get 같은 메타데이터 조회가 아니면 막고, 데이터와 자격 증명을 읽는 호출도 막습니다
  (`get-secret-value`, `s3api get-object`, `eks get-token`, `ecr get-login-password`,
  `inspector2 batch-get-code-snippet`, `ecr get-download-url-for-layer`).
- `bash -c`, `eval`, `xargs`, `sudo`, 명령 치환 안까지 확인하고, AWS를 호출하는 Python, Node.js, PowerShell 인라인 코드는
  거부합니다.
- `ssm send-command`는 호스트 점검에 쓰는 `AWS-RunShellScript` 문서일 때만 허용합니다. 평가 중에는 `inspect_host.py`만
  고정 프로브로 이 명령을 보냅니다.
- 평가 중에는 에이전트가 실행하는 `kubectl`, `helm`, `eksctl`, Kubernetes 내보내기 스크립트, `~/.kube` 읽기를 거부합니다.
- AWS 호출이 아니라 AWS CLI 설치를 바꾸는 `aws update`를 거부합니다.
- Kiro CLI에서는 내장 도구인 `use_aws`도 검사합니다.

직접 추가한 AWS 도구(예: AWS API MCP 서버)는 가드가 보지 못합니다.

**진행 확인 훅(stop gate).** 실행에 끝나지 않은 단계가 있거나 보고서가 초안 상태이면 에이전트에게 작업을 이어가도록
요청합니다. 실행을 마친 턴이 끝나면 AI 도구의 사용량을 다시 읽어, 마지막 턴까지 보고서에 반영합니다.

훅 명령은 프로젝트 폴더의 절대 경로를 쓰기 때문에, 에이전트가 하위 폴더로 이동해도 가드는 계속 검사합니다. 프로젝트
폴더를 옮겼다면 `moda-skill config --harness <client>`를 다시 실행해 주세요.

## 실행에 범위가 정해진 뒤의 규칙

실행에 `scope.json`이 생기면 가드는 더 엄격한 규칙을 적용합니다.

- 모든 AWS 호출은 그 실행의 자격 증명을 써야 합니다. 프로필 실행은 그 프로필, 환경 자격 증명 실행은 프로필 없이
  호출합니다. 헬퍼의 `--profile` 옵션도 마찬가지입니다. 자격 증명, 프로필 파일, 엔드포인트를 바꾸는 환경 변수는
  거부합니다. 실행 프로필의 `role_arn`, `source_profile`, SSO 설정을 바꾸는 것도 거부합니다.
- 헬퍼도 훅과 상관없이 자격 증명을 직접 확인합니다. `collect.py`, `supplement.py`, `list_price.py`는 다른 프로필,
  환경 자격 증명 실행에 붙은 프로필, 다른 계정의 자격 증명(`sts get-caller-identity`를 `scope.json`과 비교)을 다른
  AWS 호출보다 먼저 거부합니다.
- 에이전트가 헬퍼를 거치지 않고 실행하는 AWS 명령은 먼저 `RUN_DIR/agent-commands.json`에 적고 `plan_check.py`의 승인을
  받아야 합니다. `plan_check.py`는 그 실행의 프로필과 리전을 쓰는 단순 조회 명령만 승인합니다. 엔드포인트나 TLS 검증을
  바꾸는 옵션, 요청 내용을 출력하는 옵션, 로컬 파일을 읽는 옵션은 거부합니다. 에이전트가 직접 작성한
  `ssm send-command`도 거부합니다. 그다음 가드는 승인된 명령만 그대로 허용합니다.
- 에이전트는 `~/.aws`, 설치된 스킬, 훅 설정, 가드의 동작 기록, `moda-skill launch`가 만든 AWS 파일(`.moda/aws`),
  그 실행에서 확인한 접근 권한과 결정을 기록한 파일(`01-setup/access-check.json`, `scope.json`, 승인된 명령 목록)을
  수정할 수 없습니다.

## 실행의 자격 증명만 보이게 클라이언트 시작하기

가드와 헬퍼는 다른 프로필이나 계정을 보면 거부합니다. 이 컴퓨터의 다른 AWS 프로필을 에이전트가 아예 쓸 수 없게 하려면
클라이언트를 `moda-skill launch`로 시작해 주세요.

```bash
moda-skill launch kiro --profile assessment -- chat --trust-all-tools   # -- 뒤는 클라이언트 인자
moda-skill launch claude --environment                                  # 이 셸에 내보낸 AWS_* 자격 증명
```

이 명령은 실행 프로필만 담은 `.moda/aws/config`(`source_profile` 체인과 SSO 세션 포함)와 빈 `.moda/aws/credentials`를
만들고, 에이전트가 실행하는 명령이 이 파일을 쓰게 합니다. 키는 복사하지 않습니다. 키가 `~/.aws/credentials`에 있는
프로필은 `credential_process`(`export_credentials.py`)로 키를 받습니다. 이 스크립트는 이번 launch에서 허용하지 않은 프로필을
거부하고, 허용한 프로필은 AWS CLI(`aws configure export-credentials`)가 답하게 합니다. moda-skill 코드는 키 값을 읽거나
출력하지 않습니다. 다른 프로필은 "The config profile could not be found"로 실패합니다. 클라이언트의 모델 호출은 원래 자격 증명을
그대로 씁니다.

| 클라이언트 | 실행 자격 증명만 보는 대상 |
|---|---|
| Claude Code | 실행하는 명령(`CLAUDE_CODE_SHELL_PREFIX` 래퍼). Amazon Bedrock의 모델 호출은 원래 프로필을 씁니다. |
| Codex | 실행하는 명령(`shell_environment_policy`). `-c` 옵션 때문에 공유 백그라운드 서버 없이 실행된다는 안내가 나옵니다. |
| Kiro CLI | 프로세스 전체. Kiro는 AWS 설정이 아니라 자체 계정으로 로그인합니다. |

`--print`는 클라이언트를 시작하지 않고 계획만 보여 줍니다. launch는 선택 사항이며, 쓰지 않아도 가드와 헬퍼 검사는 그대로
적용됩니다.

## 프로필이 계정을 변경할 수 있는 경우

가능하면 읽기 전용 역할을 사용해 주세요. 관리자 역할이나 IAM 사용자의 액세스 키처럼 프로필이 계정을 변경할 수 있다면
툴킷이 다음 확인 절차를 추가합니다. 모두 읽기 전용 호출만 사용합니다.

1. **1단계에서 프로필을 확인합니다.** STS 확인이 끝나면 `verify_access.py`가 IAM 정책 시뮬레이터
   (`iam simulate-principal-policy`, 역할 세션이면 `iam get-role`도 함께)로 대표적인 변경, 데이터 읽기, 자격 증명 작업
   20가지가 허용되는지 확인합니다. 결과는 주체 유형과 함께 `write_capability`(`yes`, `no`, `unknown`)로
   `01-setup/access-check.json`에 기록됩니다. `yes`나 `unknown`이면 에이전트가 작업을 멈추고 세 가지 선택지를
   제시합니다. 읽기 전용 프로필로 바꾸기, 중단하기, 이유를 적고 이 프로필로 계속하기입니다. 시작 옵션
   `write-ok "<reason>"`을 쓰면 이유를 미리 줄 수 있습니다. 이때 에이전트는 프로필로 할 수 있는 작업을 한 줄로 알려 주고
   계속 진행합니다. 에이전트가 IAM 리소스를 만들거나 바꾸는 일은 없습니다. 시뮬레이터는 조직의 SCP와 리소스 기반 정책을
   반영하지 않습니다. 이 정책들은 권한을 더 제한할 수만 있으므로 `no`라는 결과는 그대로 믿을 수 있습니다.
2. **수집 헬퍼가 시작되지 않습니다.** 계속 진행하겠다는 결정이 `scope.json`(`write_capable_acknowledged`)에 기록되기
   전까지는 `collect.py`, `supplement.py`, `inspect_host.py --execute`가 시작되지 않습니다. 스킬 파일이 설치 매니페스트와
   다를 때도 시작되지 않습니다.
3. **가드가 실행을 그 프로필로 고정합니다.** 앞에서 설명한 규칙이 적용됩니다.
4. **마지막에 CloudTrail을 확인합니다.** `write_audit.py`가 `cloudtrail lookup-events`로 실행 기간 동안 실행 주체가 남긴
   `ReadOnly=false` 관리 이벤트를 나열합니다. 대상은 평가 범위의 모든 리전과 us-east-1입니다. 결과는 보고서의 "평가
   방법과 작성 정보"에 변경 없음, 확인된 변경, 조회하지 못한 리전 중 하나로 표시됩니다. 같은 주체로 한 다른 작업(예: 다른
   세션의 배포)도 함께 나타나기 때문에, 변경마다 그 호출을 만든 도구를 표시합니다. CloudTrail에 이벤트가 나타나기까지
   최대 15분이 걸릴 수 있고, 데이터 이벤트는 포함되지 않습니다.

## AWS CLI 보안 권고

`moda-skill doctor`와 1단계는 로컬 `aws --version`을
[aws-cli-advisories.json](../skills/aws-cli-setup/assets/aws-cli-advisories.json)에 정리한 공개 보안 권고와 비교합니다.
사용하는 버전과 플랫폼이 해당하면 권고 ID와 수정 버전을 경고로 보여 주고, 평가는 계속 진행합니다. AWS CLI 업그레이드는
편할 때 직접 해 주세요. 에이전트는 실행 중에 소프트웨어를 설치하지 않습니다.

| 권고 | 영향 범위 | 수정 버전 | 평가에 미치는 영향 |
|---|---|---|---|
| CVE-2026-151629 | Windows의 AWS CLI v2 2.36.0~2.39.0: `aws update`가 실행한 폴더의 조작된 파일을 실행할 수 있음 | 2.39.1 | 평가는 `aws update`를 실행하지 않으며, 가드가 이 명령을 거부함 |

## 저장하지 않는 것

- 자격 증명 값. 어떤 산출물에도 남기지 않습니다. 프로필을 쓰면 헬퍼 실행 환경에서 고정 키를 제거합니다.
- 데이터 내용: S3 객체, 데이터베이스 행, 큐 메시지, 로그 이벤트, 시크릿 값.
- ECS 태스크 정의, CodeBuild 프로젝트, Lambda 함수의 환경 변수 값: 이름은 남기고, 값은 파일에 쓸 때 다른 값으로
  바꿉니다.
- 소스 코드: 저장소에서는 의존성 매니페스트와 런타임 선언만 읽습니다(package.json, requirements.txt, pyproject.toml,
  pom.xml, *.csproj, go.mod, Dockerfile `FROM`). 예외는 선택 사항인 에이전트 준비도 분석(시작 옵션 `ara`, 아래)뿐이며,
  동의를 받은 뒤 워크로드의 CodeCommit 저장소와 지정한 체크아웃의 소스를 읽습니다.
- Amazon Inspector에서는 결과의 메타데이터(CVE, 패키지, 설치된 버전과 수정 버전, 심각도)만 받습니다. 코드 스니펫은
  요청하지 않습니다.

## 에이전트 준비도 분석(ARA)

기본값은 꺼짐입니다. 시작 옵션 `ara`를 주면 AWS Transform 관리형 Agentic Readiness Analysis의 43개 질문으로 에이전트
준비도를 판단합니다. 근거는 이미 읽은 계정이고, 동의하면 워크로드의 소스도 씁니다.

- **계정.** 이 질문들을 위해 새로 AWS를 호출하지 않습니다. 3, 4단계에서 수집하고 판정한 내용만 씁니다.
- **소스 읽기 동의.** 질문의 절반가량은 코드로만 답할 수 있습니다. 소스를 읽기 전에 범위 인터뷰에서 묻고, 거절하면 계정만
  쓰며 보고서에 저장소가 필요한 질문을 나열합니다. 답은 `scope.json`에 기록되고(`agentic_readiness.consented`), 동의가
  없으면 소스를 읽는 헬퍼는 실행되지 않습니다.
- **읽는 것.** 워크로드의 CodeCommit 저장소(범위 안에 있거나 범위 안 파이프라인의 CodeCommit 소스)를 `fetch_sources.py`가
  `codecommit get-repository`, `get-branch`, `get-folder`, `get-file`만으로 읽습니다. 기본 브랜치의 커밋을 기준으로
  저장소당 파일 2,000개, 20 MB까지 읽고, 바이너리와 벤더링된 파일은 건너뛰며, 실행 폴더의 `04-agentic-readiness/sources/`에
  둡니다. `ara <path>`로 지정한 로컬 체크아웃도 읽습니다. 저장소는 바꾸지 않고, 빌드, 테스트, 패키지 관리자, 네트워크
  명령도 실행하지 않습니다. 다른 Git 호스트의 저장소는 목록에만 남기고 가져오지 않습니다.
- **인용된 코드의 시크릿.** 서브에이전트는 위치만 인용하고 시크릿 값은 옮기지 않습니다. 이어서 `ara.py redact`가 모든 ARA
  산출물에서 시크릿처럼 보이는 값(대입문의 비밀번호와 토큰, 액세스 키 ID, 개인 키, URL 안의 자격 증명, Bearer 토큰, JWT)을
  가리고, 남아 있으면 스키마 검사가 실패합니다. 개수만 남깁니다(`redactions.json`). 가져온 소스 자체는 가리지 않으므로
  `sources/`와 ARA 파일은 저장소 소유자의 기밀 데이터로 다루고 실행 폴더와 함께 삭제해 주세요.
- **데이터가 가는 곳.** 인용된 내용은 에이전트가 읽으므로 다른 증거와 마찬가지로 클라이언트의 모델 제공자에게 전달됩니다.
- **수정하지 않은 정의.** ARA 정의는 고정 커밋에서 바이트 그대로 가져옵니다(`skills/aws-agentic-readiness/assets/upstream/lock.json`).
  가져온 파일을 고치면 `sync_upstream.py --check`와 테스트가 실패합니다.

## Kubernetes 점검

평가 역할에는 Kubernetes 접근 권한이 없습니다. 툴킷은 EKS 액세스 항목을 만들지 않고 토큰도 발급하지 않으며, 평가
중에는 가드가 에이전트의 `kubectl`, `helm`, `eksctl` 실행을 거부합니다. 시작 옵션 `k8s`가 없으면 검토는 AWS API로 보이는
EKS 정보만 씁니다. 옵션을 주면 Kubernetes 객체는 다음 두 가지 읽기 전용 경로 중 하나로 들어옵니다.

**가져오기(`k8s <export.json>`).** 본인의 kubectl 권한으로 내보내기를 실행하고 그 파일을 넘깁니다.

```bash
sh skills/aws-as-is-analysis/scripts/k8s_export.sh --output moda-k8s-export.json   # or k8s_export.ps1
```

스크립트는 `kubectl version`을 실행하고, 현재 컨텍스트의 API 서버 URL을 읽고, 네임스페이스, Deployment, StatefulSet,
DaemonSet, ReplicaSet, 파드, Service, Ingress, HorizontalPodAutoscaler, PodDisruptionBudget, NetworkPolicy,
ResourceQuota, LimitRange, ServiceAccount, 노드에 대해 `kubectl get -A -o json`을 실행합니다. Python 3가 있으면 파일을
쓰기 전에 객체에서 민감한 필드를 지웁니다.

**호스트를 거쳐서(`k8s`와 `ssm <instance-id>`를 함께 지정).** 같은 고정 내보내기를 SSM Run Command로 그 호스트에서
실행하며, 호스트에 이미 있는 kubectl 권한을 씁니다. 예를 들어 프라이빗 엔드포인트 클러스터에 접근하는 배스천
호스트입니다. 범위 인터뷰에서 호스트의 Kubernetes 자격 증명을 읽기 전용 `kubectl get`에 쓴다는 점을 확인받습니다.
객체는 돌려받기 전에 호스트에서 민감한 필드를 지웁니다.

두 경로 모두 Secret과 ConfigMap은 요청하지 않습니다. 컨테이너 환경 변수 값, 명령줄과 인수, 프로브 명령과 헤더,
`managedFields`, last-applied 주석, 긴 주석, 모든 `data` 필드는 저장하기 전에 지웁니다. Secret이나 데이터가 든
ConfigMap이 있는 파일은 거부합니다. 평가가 끝나면 내보낸 파일을 삭제해 주세요.
