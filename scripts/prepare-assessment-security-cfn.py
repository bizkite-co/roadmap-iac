#!/usr/bin/env python3
"""Prepare asset-free CDK templates for direct CloudFormation deployment.

These stacks use no CDK bootstrap assets or roles. Removing only CDK's
bootstrap-version SSM parameter and its validation rule lets the same
CloudFormation resources deploy in regions that have no CDKToolkit stack.
"""

import argparse
import json
from pathlib import Path


STACKS = ("RoadmapDnssecStack", "RoadmapGuardDutyWestStack", "RoadmapGuardDutyEastStack")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    args.destination.mkdir(parents=True, exist_ok=True)

    for stack in STACKS:
        template_path = args.source / f"{stack}.template.json"
        template = json.loads(template_path.read_text(encoding="utf-8"))
        parameters = template.get("Parameters", {})
        if "BootstrapVersion" in parameters:
            del parameters["BootstrapVersion"]
            if not parameters:
                del template["Parameters"]
        rules = template.get("Rules", {})
        rules.pop("CheckBootstrapVersion", None)
        if not rules:
            template.pop("Rules", None)
        (args.destination / template_path.name).write_text(
            json.dumps(template, indent=2) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
