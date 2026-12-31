def generate_rca():

    return {
        "incident": "High CPU Usage",
        "root_cause": "Application Resource Saturation",
        "recommendation": "Scale Kubernetes Deployment"
    }

print(generate_rca())
