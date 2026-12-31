import json

print("AIOps Alert Analysis")

with open("sample-alert.json") as f:
    alert = json.load(f)

print(f"Alert Name: {alert['alertname']}")

if alert["alertname"] == "HighCPUUsage":
    print("\nSuggested Root Causes:")
    print("- Traffic Spike")
    print("- Resource Saturation")
    print("- Memory Pressure")

    print("\nRecommended Actions:")
    print("- Check Grafana Dashboards")
    print("- Review Application Logs")
    print("- Scale Deployment")
