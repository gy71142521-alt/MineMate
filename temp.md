 .\scripts\test-mine-vein.ps1 -Player ArmothRain -Resource raw_iron -Mode whole_vein
[Skill] execution_id=b0e89ac34a3647d7b5ebc6e1bf0eb1e6 mode=whole_vein strategy=region
[Skill] status=running stage= inventory=/3 mined= cleared= calls=0
[Skill] status=running stage= inventory=/3 mined= cleared= calls=1
[Skill] status=failed stage=incomplete inventory=11/3 mined=0 cleared=0 calls=12
{
    "execution_id":  "b0e89ac34a3647d7b5ebc6e1bf0eb1e6",
    "player":  "ArmothRain",
    "request_id":  "vein-b28b3d4f92c745c98576c98ccb62ddb1",
    "skill":  "mine_vein",
    "success":  false,
    "status":  "failed",
    "data":  {
                 "stage":  "incomplete",
                 "query":  "raw_iron",
                 "item_name":  "raw_iron",
                 "count_mode":  "total",
                 "requested_total":  null,
                 "initial_count":  11,
                 "current_count":  11,
                 "collected":  0,
                 "remaining":  null,
                 "origin":  {
                                "x":  7.238772029543282,
                                "y":  -60,
                                "z":  86.05450562243608
                            },
                 "search_center":  {
                                       "x":  7.238772029543282,
                                       "y":  -60,
                                       "z":  86.05450562243608
                                   },
                 "dimension":  "overworld",
                 "sources":  [
                                 "deepslate_iron_ore",
                                 "iron_ore"
                             ],
                 "sources_truncated":  false,
                 "scans":  0,
                 "search_radius":  16,
                 "coverage_complete":  false,
                 "candidates_truncated":  false,
                 "attempt_count":  0,
                 "blocks_mined":  0,
                 "attempts":  [

                              ],
                 "tool_name":  null,
                 "clear_enabled":  true,
                 "clear_budget":  64,
                 "cleared_blocks":  0,
                 "clear_attempts":  [

                                    ],
                 "seed":  null,
                 "mined":  [

                           ],
                 "bounds":  null,
                 "route_steps":  0,
                 "route_history":  [

                                   ],
                 "completion_scope":  "identified_region",
                 "vein_exhausted":  false,
                 "strategy":  "region",
                 "mode":  "whole_vein",
                 "batches":  0,
                 "batch_history":  [

                                   ],
                 "scaffolds":  [

                               ],
                 "placed_count":  0,
                 "cleanup_verified":  false,
                 "drops_verified":  false,
                 "discovery_complete":  false,
                 "region_check":  null,
                 "failure":  "ORE_SEED_NOT_FOUND"
             },
    "error":  {
                  "code":  "ORE_SEED_NOT_FOUND",
                  "message":  "æ§è¡æªç¡®è®¤æææ»¡è¶³ï¼è¯·æçæ§è¡è®°å½ä¸æ¸¸æç°åºï¼ªèªå¨éè¯ã"
              },
    "verification":  null,
    "steps":  [
                  {
                      "request_id":  "b0e89ac34a3647d7b5ebc6e1bf0eb1e6_1",
                      "tool":  "resolve_resource",
                      "arguments":  {
                                        "query":  "raw_iron",
                                        "kind":  "item"
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "resolve_resource",
                                     "data":  {
                                                  "status":  "completed",
                                                  "available":  true,
                                                  "source":  "runtime_registry",
                                                  "query":  "raw_iron",
                                                  "kind":  "item",
                                                  "candidates":  [
                                                                     {
                                                                         "kind":  "item",
                                                                         "name":  "raw_iron",
                                                                         "displayName":  "Raw Iron",
                                                                         "id":  810,
                                                                         "stackSize":  64,
                                                                         "confidence":  1
                                                                     },
                                                                     {
                                                                         "kind":  "item",
                                                                         "name":  "raw_iron_block",
                                                                         "displayName":  "Block of Raw Iron",
                                                                         "id":  82,
                                                                         "stackSize":  64,
                                                                         "confidence":  0.85
                                                                     }
                                                                 ],
                                                  "ambiguous":  false,
                                                  "truncated":  false,
                                                  "registryVersion":  "1.21.1"
                                              },
                                     "error":  null
                                 },
                      "before":  null,
                      "after":  null
                  },
                  {
                      "request_id":  "b0e89ac34a3647d7b5ebc6e1bf0eb1e6_2",
                      "tool":  "inspect_mining_sources",
                      "arguments":  {
                                        "item_name":  "raw_iron",
                                        "max_results":  16
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "inspect_mining_sources",
                                     "data":  {
                                                  "status":  "completed",
                                                  "item":  "raw_iron",
                                                  "sources":  [
                                                                  {
                                                                      "name":  "deepslate_iron_ore"
                                                                  },
                                                                  {
                                                                      "name":  "iron_ore"
                                                                  }
                                                              ],
                                                  "available":  true,
                                                  "truncated":  false,
                                                  "source":  "runtime_registry",
                                                  "lootRulesVerified":  false
                                              },
                                     "error":  null
                                 },
                      "before":  null,
                      "after":  null
                  },
                  {
                      "request_id":  "b0e89ac34a3647d7b5ebc6e1bf0eb1e6_3",
                      "tool":  "find_block",
                      "arguments":  {
                                        "block_name":  "deepslate_iron_ore",
                                        "radius":  16,
                                        "max_results":  16
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "find_block",
                                     "data":  {
                                                  "status":  "completed",
                                                  "blocks":  [

                                                             ],
                                                  "truncated":  false
                                              },
                                     "error":  null
                                 },
                      "before":  null,
                      "after":  null
                  },
                  {
                      "request_id":  "b0e89ac34a3647d7b5ebc6e1bf0eb1e6_4",
                      "tool":  "find_block",
                      "arguments":  {
                                        "block_name":  "iron_ore",
                                        "radius":  16,
                                        "max_results":  16
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "find_block",
                                     "data":  {
                                                  "status":  "completed",
                                                  "blocks":  [
                                                                 {
                                                                     "name":  "iron_ore",
                                                                     "position":  {
                                                                                      "x":  9,
                                                                                      "y":  -59,
                                                                                      "z":  87
                                                                                  },
                                                                     "distance":  2.2351473289078894,
                                                                     "visible":  false,
                                                                     "diggable":  true
                                                                 },
                                                                 {
                                                                     "name":  "iron_ore",
                                                                     "position":  {
                                                                                      "x":  10,
                                                                                      "y":  -60,
                                                                                      "z":  86
                                                                                  },
                                                                     "distance":  2.761765878511369,
                                                                     "visible":  false,
                                                                     "diggable":  true
                                                                 },
                                                                 {
                                                                     "name":  "iron_ore",
                                                                     "position":  {
                                                                                      "x":  10,
                                                                                      "y":  -59,
                                                                                      "z":  86
                                                                                  },
                                                                     "distance":  2.9372352251240748,
                                                                     "visible":  false,
                                                                     "diggable":  true
                                                                 },
                                                                 {
                                                                     "name":  "iron_ore",
                                                                     "position":  {
                                                                                      "x":  10,
                                                                                      "y":  -59,
                                                                                      "z":  87
                                                                                  },
                                                                     "distance":  3.0851806305040728,
                                                                     "visible":  false,
                                                                     "diggable":  true
                                                                 },
                                                                 {
                                                                     "name":  "iron_ore",
                                                                     "position":  {
                                                                                      "x":  10,
                                                                                      "y":  -58,
                                                                                      "z":  86
                                                                                  },
                                                                     "distance":  3.4098901401232373,
                                                                     "visible":  false,
                                                                     "diggable":  true
                                                                 },
                                                                 {
                                                                     "name":  "iron_ore",
                                                                     "position":  {
                                                                                      "x":  11,
                                                                                      "y":  -60,
                                                                                      "z":  86
                                                                                  },
                                                                     "distance":  3.7616228822973614,
                                                                     "visible":  false,
                                                                     "diggable":  true
                                                                 },
                                                                 {
                                                                     "name":  "iron_ore",
                                                                     "position":  {
                                                                                      "x":  11,
                                                                                      "y":  -59,
                                                                                      "z":  86
                                                                                  },
                                                                     "distance":  3.8922752611580687,
                                                                     "visible":  false,
                                                                     "diggable":  true
                                                                 },
                                                                 {
                                                                     "name":  "iron_ore",
                                                                     "position":  {
                                                                                      "x":  11,
                                                                                      "y":  -59,
                                                                                      "z":  87
                                                                                  },
                                                                     "distance":  4.005096186579162,
                                                                     "visible":  false,
                                                                     "diggable":  true
                                                                 },
                                                                 {
                                                                     "name":  "iron_ore",
                                                                     "position":  {
                                                                                      "x":  11,
                                                                                      "y":  -59,
                                                                                      "z":  85
                                                                                  },
                                                                     "distance":  4.032222458334272,
                                                                     "visible":  false,
                                                                     "diggable":  true
                                                                 },
                                                                 {
                                                                     "name":  "iron_ore",
                                                                     "position":  {
                                                                                      "x":  12,
                                                                                      "y":  -59,
                                                                                      "z":  85
                                                                                  },
                                                                     "distance":  4.978079337898174,
                                                                     "visible":  false,
                                                                     "diggable":  false
                                                                 }
                                                             ],
                                                  "truncated":  false
                                              },
                                     "error":  null
                                 },
                      "before":  null,
                      "after":  null
                  },
                  {
                      "request_id":  "b0e89ac34a3647d7b5ebc6e1bf0eb1e6_5",
                      "tool":  "inspect_vein",
                      "arguments":  {
                                        "position":  {
                                                         "x":  9,
                                                         "y":  -59,
                                                         "z":  87
                                                     },
                                        "block_name":  "iron_ore"
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "inspect_vein",
                                     "data":  {
                                                  "status":  "completed",
                                                  "blocks":  [

                                                             ],
                                                  "scanned":  7,
                                                  "source":  "exposed_neighbors"
                                              },
                                     "error":  null
                                 },
                      "before":  null,
                      "after":  null
                  },
                  {
                      "request_id":  "b0e89ac34a3647d7b5ebc6e1bf0eb1e6_6",
                      "tool":  "inspect_vein",
                      "arguments":  {
                                        "position":  {
                                                         "x":  10,
                                                         "y":  -60,
                                                         "z":  86
                                                     },
                                        "block_name":  "iron_ore"
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "inspect_vein",
                                     "data":  {
                                                  "status":  "completed",
                                                  "blocks":  [

                                                             ],
                                                  "scanned":  7,
                                                  "source":  "exposed_neighbors"
                                              },
                                     "error":  null
                                 },
                      "before":  null,
                      "after":  null
                  },
                  {
                      "request_id":  "b0e89ac34a3647d7b5ebc6e1bf0eb1e6_7",
                      "tool":  "inspect_vein",
                      "arguments":  {
                                        "position":  {
                                                         "x":  10,
                                                         "y":  -59,
                                                         "z":  86
                                                     },
                                        "block_name":  "iron_ore"
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "inspect_vein",
                                     "data":  {
                                                  "status":  "completed",
                                                  "blocks":  [
                                                                 {
                                                                     "name":  "iron_ore",
                                                                     "position":  {
                                                                                      "x":  10,
                                                                                      "y":  -58,
                                                                                      "z":  86
                                                                                  },
                                                                     "visible":  false
                                                                 }
                                                             ],
                                                  "scanned":  7,
                                                  "source":  "exposed_neighbors"
                                              },
                                     "error":  null
                                 },
                      "before":  null,
                      "after":  null
                  },
                  {
                      "request_id":  "b0e89ac34a3647d7b5ebc6e1bf0eb1e6_8",
                      "tool":  "inspect_vein",
                      "arguments":  {
                                        "position":  {
                                                         "x":  10,
                                                         "y":  -59,
                                                         "z":  87
                                                     },
                                        "block_name":  "iron_ore"
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "inspect_vein",
                                     "data":  {
                                                  "status":  "completed",
                                                  "blocks":  [

                                                             ],
                                                  "scanned":  7,
                                                  "source":  "exposed_neighbors"
                                              },
                                     "error":  null
                                 },
                      "before":  null,
                      "after":  null
                  },
                  {
                      "request_id":  "b0e89ac34a3647d7b5ebc6e1bf0eb1e6_9",
                      "tool":  "inspect_vein",
                      "arguments":  {
                                        "position":  {
                                                         "x":  10,
                                                         "y":  -58,
                                                         "z":  86
                                                     },
                                        "block_name":  "iron_ore"
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "inspect_vein",
                                     "data":  {
                                                  "status":  "completed",
                                                  "blocks":  [
                                                                 {
                                                                     "name":  "iron_ore",
                                                                     "position":  {
                                                                                      "x":  10,
                                                                                      "y":  -58,
                                                                                      "z":  86
                                                                                  },
                                                                     "visible":  false
                                                                 }
                                                             ],
                                                  "scanned":  7,
                                                  "source":  "exposed_neighbors"
                                              },
                                     "error":  null
                                 },
                      "before":  null,
                      "after":  null
                  },
                  {
                      "request_id":  "b0e89ac34a3647d7b5ebc6e1bf0eb1e6_10",
                      "tool":  "inspect_vein",
                      "arguments":  {
                                        "position":  {
                                                         "x":  11,
                                                         "y":  -60,
                                                         "z":  86
                                                     },
                                        "block_name":  "iron_ore"
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "inspect_vein",
                                     "data":  {
                                                  "status":  "completed",
                                                  "blocks":  [

                                                             ],
                                                  "scanned":  7,
                                                  "source":  "exposed_neighbors"
                                              },
                                     "error":  null
                                 },
                      "before":  null,
                      "after":  null
                  },
                  {
                      "request_id":  "b0e89ac34a3647d7b5ebc6e1bf0eb1e6_11",
                      "tool":  "inspect_vein",
                      "arguments":  {
                                        "position":  {
                                                         "x":  11,
                                                         "y":  -59,
                                                         "z":  86
                                                     },
                                        "block_name":  "iron_ore"
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "inspect_vein",
                                     "data":  {
                                                  "status":  "completed",
                                                  "blocks":  [

                                                             ],
                                                  "scanned":  7,
                                                  "source":  "exposed_neighbors"
                                              },
                                     "error":  null
                                 },
                      "before":  null,
                      "after":  null
                  },
                  {
                      "request_id":  "b0e89ac34a3647d7b5ebc6e1bf0eb1e6_12",
                      "tool":  "inspect_vein",
                      "arguments":  {
                                        "position":  {
                                                         "x":  11,
                                                         "y":  -59,
                                                         "z":  87
                                                     },
                                        "block_name":  "iron_ore"
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "inspect_vein",
                                     "data":  {
                                                  "status":  "completed",
                                                  "blocks":  [

                                                             ],
                                                  "scanned":  7,
                                                  "source":  "exposed_neighbors"
                                              },
                                     "error":  null
                                 },
                      "before":  null,
                      "after":  null
                  }
              ],
    "calls":  12,
    "created_at":  1796031928.784555,
    "updated_at":  1796031929.7929263
}