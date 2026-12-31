// Generated from synthetic fixtures by scripts/build_demo.py.
const DEMO = {
  "cases": {
    "001": {
      "source": {
        "kind": "note",
        "text": "SYNTHETIC TRAINING NOTE    DEMO-PATIENT-01   /   f/u\nPrior imaging mentioned in chart.  Report requested from outside\nsite -- still waiting. Pt says copy sent last wk, no report in packet.\n\nPlan per Demo Clinician 01\n  MRI ordered (see DEMO-MRI-001).  order attached.\n  site: Demo Imaging Center 01\n\nRegistration addendum  /  Demo Plan A\nmember # 000742   [copied again from card: 000742]\n"
      },
      "order": {
        "order_id": "DEMO-MRI-001",
        "patient_id": "DEMO-PATIENT-01",
        "member_id": "000742",
        "health_plan": "Demo Plan A",
        "ordering_provider": "Demo Clinician 01",
        "facility": "Demo Imaging Center 01",
        "exam": "MRI",
        "attachments": [
          "order"
        ]
      },
      "fields": {
        "order_id": {
          "value": "DEMO-MRI-001",
          "status": "supported",
          "origin": "note",
          "evidence": "MRI ordered (see DEMO-MRI-001). order attached.",
          "alternatives": []
        },
        "patient_id": {
          "value": "DEMO-PATIENT-01",
          "status": "supported",
          "origin": "note",
          "evidence": "SYNTHETIC TRAINING NOTE DEMO-PATIENT-01 / f/u",
          "alternatives": []
        },
        "health_plan": {
          "value": "Demo Plan A",
          "status": "supported",
          "origin": "note",
          "evidence": "Registration addendum / Demo Plan A",
          "alternatives": []
        },
        "member_id": {
          "value": "000742",
          "status": "supported",
          "origin": "note",
          "evidence": "member # 000742 [copied again from card: 000742]",
          "alternatives": []
        },
        "ordering_provider": {
          "value": "Demo Clinician 01",
          "status": "supported",
          "origin": "note",
          "evidence": "Plan per Demo Clinician 01",
          "alternatives": []
        },
        "facility": {
          "value": "Demo Imaging Center 01",
          "status": "supported",
          "origin": "note",
          "evidence": "site: Demo Imaging Center 01",
          "alternatives": []
        },
        "exam": {
          "value": "MRI",
          "status": "supported",
          "origin": "note",
          "evidence": "MRI ordered (see DEMO-MRI-001). order attached.",
          "alternatives": []
        }
      },
      "attachments": [
        "order"
      ],
      "report_statement": {
        "label": "not_attached",
        "evidence": "no report in packet",
        "verified": true
      },
      "checks": {
        "office-a": {
          "0": {
            "findings": [
              0,
              1,
              2
            ],
            "follow_up": 3
          },
          "1": {
            "findings": [
              1,
              2
            ],
            "follow_up": 4
          },
          "2": {
            "findings": [
              0,
              2,
              5
            ],
            "follow_up": 6
          },
          "3": {
            "findings": [
              2,
              5
            ],
            "follow_up": 7
          },
          "4": {
            "findings": [
              0,
              1
            ],
            "follow_up": 8
          },
          "5": {
            "findings": [
              1
            ],
            "follow_up": 9
          },
          "6": {
            "findings": [
              0,
              5
            ],
            "follow_up": 10
          },
          "7": {
            "findings": [
              5
            ],
            "follow_up": null
          }
        },
        "office-b": {
          "0": {
            "findings": [
              11
            ],
            "follow_up": 12
          },
          "1": {
            "findings": [],
            "follow_up": null
          },
          "2": {
            "findings": [
              11,
              5
            ],
            "follow_up": 12
          },
          "3": {
            "findings": [
              5
            ],
            "follow_up": null
          },
          "4": {
            "findings": [
              11
            ],
            "follow_up": 12
          },
          "5": {
            "findings": [],
            "follow_up": null
          },
          "6": {
            "findings": [
              11,
              5
            ],
            "follow_up": 12
          },
          "7": {
            "findings": [
              5
            ],
            "follow_up": null
          }
        }
      }
    },
    "002": {
      "source": {
        "kind": "note",
        "text": "FICTIONAL RECORD / follow-up    DEMO-MRI-002\nDemo Clinician 02  -  pt DEMO-PATIENT-02\nprior report reviewed. MRI order entered today.\norder + outside report attached\n\nscheduling: site TBD. waiting for pt to call back.\nOLD SITE in chart was for a prior visit only.\n\nreg addendum ... Demo Plan B, ID 000851\n"
      },
      "order": {
        "order_id": "DEMO-MRI-002",
        "patient_id": "DEMO-PATIENT-02",
        "member_id": "000851",
        "health_plan": "Demo Plan B",
        "ordering_provider": "Demo Clinician 02",
        "exam": "MRI",
        "attachments": [
          "order",
          "report"
        ]
      },
      "fields": {
        "order_id": {
          "value": "DEMO-MRI-002",
          "status": "supported",
          "origin": "note",
          "evidence": "FICTIONAL RECORD / follow-up DEMO-MRI-002",
          "alternatives": []
        },
        "patient_id": {
          "value": "DEMO-PATIENT-02",
          "status": "supported",
          "origin": "note",
          "evidence": "Demo Clinician 02 - pt DEMO-PATIENT-02",
          "alternatives": []
        },
        "health_plan": {
          "value": "Demo Plan B",
          "status": "supported",
          "origin": "note",
          "evidence": "reg addendum ... Demo Plan B, ID 000851",
          "alternatives": []
        },
        "member_id": {
          "value": "000851",
          "status": "supported",
          "origin": "note",
          "evidence": "reg addendum ... Demo Plan B, ID 000851",
          "alternatives": []
        },
        "ordering_provider": {
          "value": "Demo Clinician 02",
          "status": "supported",
          "origin": "note",
          "evidence": "Demo Clinician 02 - pt DEMO-PATIENT-02",
          "alternatives": []
        },
        "facility": {
          "value": null,
          "status": "unknown",
          "origin": "note",
          "evidence": null,
          "alternatives": [],
          "reason": "returned_empty"
        },
        "exam": {
          "value": "MRI",
          "status": "supported",
          "origin": "note",
          "evidence": "prior report reviewed. MRI order entered today.",
          "alternatives": []
        }
      },
      "attachments": [
        "order",
        "report"
      ],
      "report_statement": {
        "label": "attached",
        "evidence": "order + outside report attached",
        "verified": true
      },
      "checks": {
        "office-a": {
          "0": {
            "findings": [
              0,
              1,
              2,
              13
            ],
            "follow_up": 14
          },
          "1": {
            "findings": [
              1,
              2,
              13
            ],
            "follow_up": 15
          },
          "2": {
            "findings": [
              0,
              2
            ],
            "follow_up": 16
          },
          "3": {
            "findings": [
              2
            ],
            "follow_up": 17
          },
          "4": {
            "findings": [
              0,
              1,
              13
            ],
            "follow_up": 18
          },
          "5": {
            "findings": [
              1,
              13
            ],
            "follow_up": 19
          },
          "6": {
            "findings": [
              0
            ],
            "follow_up": 20
          },
          "7": {
            "findings": [],
            "follow_up": null
          }
        },
        "office-b": {
          "0": {
            "findings": [
              11,
              13
            ],
            "follow_up": 21
          },
          "1": {
            "findings": [
              13
            ],
            "follow_up": null
          },
          "2": {
            "findings": [
              11
            ],
            "follow_up": 21
          },
          "3": {
            "findings": [],
            "follow_up": null
          },
          "4": {
            "findings": [
              11,
              13
            ],
            "follow_up": 21
          },
          "5": {
            "findings": [
              13
            ],
            "follow_up": null
          },
          "6": {
            "findings": [
              11
            ],
            "follow_up": 21
          },
          "7": {
            "findings": [],
            "follow_up": null
          }
        }
      }
    }
  },
  "facilities": [
    "Demo Imaging Center 01",
    "Demo Imaging Center 02"
  ],
  "policies": {
    "office-a": {
      "policy_id": "A-MRI-v1",
      "title": "Fictional Office A · MRI request checklist",
      "version": 1,
      "sections": [
        {
          "policy_id": "A-MRI-v1",
          "section": "§1",
          "text": "Fictional Office A checklist: an MRI request packet must hold the order and the accompanying report before staff prepare it for export."
        },
        {
          "policy_id": "A-MRI-v1",
          "section": "§2",
          "text": "Fictional Office A checklist: name the plan, member identifier, ordering provider, current imaging facility and exam before export. A facility from a prior visit does not count."
        }
      ]
    },
    "office-b": {
      "policy_id": "B-MRI-v1",
      "title": "Fictional Office B · MRI request checklist",
      "version": 1,
      "sections": [
        {
          "policy_id": "B-MRI-v1",
          "section": "§1",
          "text": "Fictional Office B checklist: the order alone is accepted for an MRI request. A report may follow later and is not required for export."
        },
        {
          "policy_id": "B-MRI-v1",
          "section": "§2",
          "text": "Fictional Office B checklist: name the plan, member identifier, ordering provider and exam before export. The imaging facility may stay pending."
        }
      ]
    }
  },
  "messages": [
    {
      "code": "missing_document",
      "blocking": true,
      "message": "The order is required and is not in the attachment inventory.",
      "citation": {
        "policy_id": "A-MRI-v1",
        "section": "§1",
        "text": "Fictional Office A checklist: an MRI request packet must hold the order and the accompanying report before staff prepare it for export."
      },
      "target": "order"
    },
    {
      "code": "missing_document",
      "blocking": true,
      "message": "The report is required and is not in the attachment inventory.",
      "citation": {
        "policy_id": "A-MRI-v1",
        "section": "§1",
        "text": "Fictional Office A checklist: an MRI request packet must hold the order and the accompanying report before staff prepare it for export."
      },
      "target": "report"
    },
    {
      "code": "missing_field",
      "blocking": true,
      "message": "The current imaging facility is required and is unknown.",
      "citation": {
        "policy_id": "A-MRI-v1",
        "section": "§2",
        "text": "Fictional Office A checklist: name the plan, member identifier, ordering provider, current imaging facility and exam before export. A facility from a prior visit does not count."
      },
      "target": "facility"
    },
    "Subject: Information needed for MRI request DEMO-MRI-001\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-001. Our office checklist asks for the following before we can finish it:\n\n- A copy of the order (A-MRI-v1 §1). We have not received it in the packet.\n- A copy of the report (A-MRI-v1 §1). We have not received it in the packet.\n- The current imaging facility (A-MRI-v1 §2).\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    "Subject: Information needed for MRI request DEMO-MRI-001\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-001. Our office checklist asks for the following before we can finish it:\n\n- A copy of the report (A-MRI-v1 §1). We have not received it in the packet.\n- The current imaging facility (A-MRI-v1 §2).\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    {
      "code": "inventory_differs_from_note",
      "blocking": false,
      "message": "The inventory lists a report, but the note says it has not arrived. Check the packet.",
      "citation": null,
      "target": "report"
    },
    "Subject: Information needed for MRI request DEMO-MRI-001\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-001. Our office checklist asks for the following before we can finish it:\n\n- A copy of the order (A-MRI-v1 §1). We have not received it in the packet.\n- The current imaging facility (A-MRI-v1 §2).\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    "Subject: Information needed for MRI request DEMO-MRI-001\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-001. Our office checklist asks for the following before we can finish it:\n\n- The current imaging facility (A-MRI-v1 §2).\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    "Subject: Information needed for MRI request DEMO-MRI-001\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-001. Our office checklist asks for the following before we can finish it:\n\n- A copy of the order (A-MRI-v1 §1). We have not received it in the packet.\n- A copy of the report (A-MRI-v1 §1). We have not received it in the packet.\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    "Subject: Information needed for MRI request DEMO-MRI-001\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-001. Our office checklist asks for the following before we can finish it:\n\n- A copy of the report (A-MRI-v1 §1). We have not received it in the packet.\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    "Subject: Information needed for MRI request DEMO-MRI-001\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-001. Our office checklist asks for the following before we can finish it:\n\n- A copy of the order (A-MRI-v1 §1). We have not received it in the packet.\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    {
      "code": "missing_document",
      "blocking": true,
      "message": "The order is required and is not in the attachment inventory.",
      "citation": {
        "policy_id": "B-MRI-v1",
        "section": "§1",
        "text": "Fictional Office B checklist: the order alone is accepted for an MRI request. A report may follow later and is not required for export."
      },
      "target": "order"
    },
    "Subject: Information needed for MRI request DEMO-MRI-001\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-001. Our office checklist asks for the following before we can finish it:\n\n- A copy of the order (B-MRI-v1 §1). We have not received it in the packet.\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    {
      "code": "mention_without_document",
      "blocking": false,
      "message": "The note reads as if a report is attached, but no report is in the inventory. A mention does not add a document.",
      "citation": null,
      "target": "report"
    },
    "Subject: Information needed for MRI request DEMO-MRI-002\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-002. Our office checklist asks for the following before we can finish it:\n\n- A copy of the order (A-MRI-v1 §1). We have not received it in the packet.\n- A copy of the report (A-MRI-v1 §1). We have not received it in the packet.\n- The current imaging facility (A-MRI-v1 §2).\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    "Subject: Information needed for MRI request DEMO-MRI-002\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-002. Our office checklist asks for the following before we can finish it:\n\n- A copy of the report (A-MRI-v1 §1). We have not received it in the packet.\n- The current imaging facility (A-MRI-v1 §2).\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    "Subject: Information needed for MRI request DEMO-MRI-002\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-002. Our office checklist asks for the following before we can finish it:\n\n- A copy of the order (A-MRI-v1 §1). We have not received it in the packet.\n- The current imaging facility (A-MRI-v1 §2).\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    "Subject: Information needed for MRI request DEMO-MRI-002\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-002. Our office checklist asks for the following before we can finish it:\n\n- The current imaging facility (A-MRI-v1 §2).\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    "Subject: Information needed for MRI request DEMO-MRI-002\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-002. Our office checklist asks for the following before we can finish it:\n\n- A copy of the order (A-MRI-v1 §1). We have not received it in the packet.\n- A copy of the report (A-MRI-v1 §1). We have not received it in the packet.\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    "Subject: Information needed for MRI request DEMO-MRI-002\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-002. Our office checklist asks for the following before we can finish it:\n\n- A copy of the report (A-MRI-v1 §1). We have not received it in the packet.\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    "Subject: Information needed for MRI request DEMO-MRI-002\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-002. Our office checklist asks for the following before we can finish it:\n\n- A copy of the order (A-MRI-v1 §1). We have not received it in the packet.\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    "Subject: Information needed for MRI request DEMO-MRI-002\n\nHello,\n\nWe are preparing the MRI request for order DEMO-MRI-002. Our office checklist asks for the following before we can finish it:\n\n- A copy of the order (B-MRI-v1 §1). We have not received it in the packet.\n\nPlease send these to our office. Thank you.\n\n[Draft for staff review. Nothing has been sent. Staff choose the recipient.]"
  ],
  "locations": {
    "health_plan": "§1 · plan name",
    "member_id": "§1 · member identifier",
    "ordering_provider": "§2 · ordering physician’s name",
    "facility": "§3 · facility name",
    "exam": "§4 · exam selection"
  },
  "reference": {
    "form_id": "GR-69749 (12-25)",
    "scope": "Partial administrative mapping of page 1, sections 1–4. No insurer has validated this format."
  }
};
