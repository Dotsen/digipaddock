"""kd-devcheck-main (KD-9573): root's timer reads the target heads of the projects whose passport checks anything and
asks the cabinet's devcheck.main for each; the cabinet decides what runs."""

import json

import pytest

from kd import contours as contour_file
from kd import devcheck_main as dm
from kd.cabinet.client import CabinetError

HOST = {"forge_ssh_url": "ssh://git@forge.example.test/{repo}.git"}
REPOS = {
    "digipaddock": ("acme/app", "main"),
    "digipaddock-deploy": ("acme/deploy", "main"),
    "api": ("acme/api", "main"),
}
CONTOURS = {
    "app-ci": contour_file.Contour(
        "app-ci", "local", ("digipaddock", "digipaddock-deploy"), False, 2
    )
}
CHECKS = {
    "digipaddock": ("app-ci", ["unit"], 1800),
    "digipaddock-deploy": ("app-ci", ["unit"], 900),
}
APP, DEPLOY = "1" * 40, "2" * 40


class Git:
    def __init__(self, heads=None, fail=()):
        self.calls, self.fail = [], set(fail)
        self.heads = heads or {"acme/app": APP, "acme/deploy": DEPLOY}

    def __call__(self, argv):
        self.calls.append(list(argv))
        repo = argv[2].split("forge.example.test/", 1)[1][: -len(".git")]
        if repo in self.fail:
            return 128, "fatal: Could not read from remote repository."
        return 0, f"{self.heads[repo]}\t{argv[3]}\n"


class Client:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def call(self, request):
        self.calls.append(request)
        if self.fail:
            raise CabinetError("unavailable", "board unavailable")
        return {"operation": {"id": "f" * 32, "state": "pending"}, "created": True}


def test_each_checked_project_asks_its_head_with_the_contours_other_heads():
    git, client, lines = Git(), Client(), []
    assert (
        dm.run(
            git=git,
            client=client,
            repos=REPOS,
            host=HOST,
            checks=CHECKS,
            contours=CONTOURS,
            log=lines.append,
        )
        == 0
    )
    assert client.calls == [
        {
            "op": "devcheck.main",
            "project": "digipaddock",
            "repo": "acme/app",
            "head": APP,
            "target": "main",
            "profiles": ["unit"],
            "contour": "app-ci",
            "timeout_s": 1800,
            "set": {"digipaddock-deploy": DEPLOY},
        },
        {
            "op": "devcheck.main",
            "project": "digipaddock-deploy",
            "repo": "acme/deploy",
            "head": DEPLOY,
            "target": "main",
            "profiles": ["unit"],
            "contour": "app-ci",
            "timeout_s": 900,
            "set": {"digipaddock": APP},
        },
    ]
    assert [
        "ls-remote",
        "--exit-code",
        "ssh://git@forge.example.test/acme/app.git",
        "refs/heads/main",
    ] in git.calls
    assert all("queued" in line for line in lines)


def test_an_unreadable_head_is_that_projects_error_alone():
    client, lines = Client(), []
    rc = dm.run(
        git=Git(fail={"acme/deploy"}),
        client=client,
        repos=REPOS,
        host=HOST,
        checks={"digipaddock-deploy": CHECKS["digipaddock-deploy"]},
        contours=CONTOURS,
        log=lines.append,
    )
    assert rc == 1 and client.calls == [] and "Could not read" in lines[0]
    client = Client()
    rc = dm.run(
        git=Git(),
        client=client,
        repos=REPOS,
        host=HOST,
        checks={**CHECKS, "api": ("api-ci", ["unit"], 1800)},
        contours=CONTOURS,
        log=[].append,
    )
    assert rc == 1 and [c["project"] for c in client.calls] == [
        "digipaddock",
        "digipaddock-deploy",
    ]


def test_a_cabinet_that_does_not_take_it_fails_the_run():
    lines = []
    assert (
        dm.run(
            git=Git(),
            client=Client(fail=True),
            repos=REPOS,
            host=HOST,
            checks=CHECKS,
            contours=CONTOURS,
            log=lines.append,
        )
        == 1
    )
    assert "did not take it" in lines[0]


def test_only_a_passport_with_a_contour_and_required_profiles_is_checked(tmp_path):
    path = tmp_path / "repos.json"
    path.write_text(
        json.dumps(
            {
                "digipaddock": {
                    "repo": "acme/app",
                    "checks": {
                        "contour": "app-ci",
                        "profiles": {
                            "unit": {"required": True},
                            "e2e": {"required": False},
                        },
                    },
                },
                "digipaddock-deploy": {
                    "repo": "acme/deploy",
                    "checks": {
                        "contour": "app-ci",
                        "timeout_s": 99999,
                        "profiles": {"unit": {"required": True}},
                    },
                },
                "api": {"repo": "acme/api"},
                "alert": {
                    "repo": "acme/alert",
                    "checks": {
                        "contour": "app-ci",
                        "profiles": {"unit": {"required": False}},
                    },
                },
                "keeta": {
                    "repo": "acme/keeta",
                    "checks": {
                        "contour": "../x",
                        "profiles": {"unit": {"required": True}},
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    assert dm.passports(str(path)) == {
        "digipaddock": ("app-ci", ["unit"], 1800),
        "digipaddock-deploy": ("app-ci", ["unit"], 3600),
    }


@pytest.mark.parametrize("argv", [[], ["now"], ["run", "x"]])
def test_one_form_only(argv, capsys):
    assert dm.main(argv) == 2 and "kd-devcheck-main run" in capsys.readouterr().err
