PS D:\桌面\MineMate> .\scripts\test-chop-tree.ps1 -Player ArmothRain
[Skill] execution_id=4b092d4c17314d8998857a0fc7498870 skill=chop_tree
[Skill] status=running stage= inventory= mined=1 climbs= cleared= calls=0
[Skill] status=failed stage=incomplete inventory=0 mined=0 climbs=0 cleared=0 calls=3
{
    "execution_id":  "4b092d4c17314d8998857a0fc7498870",
    "player":  "ArmothRain",
    "request_id":  "tree-cd706495c3a04027b056cda99dadbb5f",
    "skill":  "chop_tree",
    "success":  false,
    "status":  "failed",
    "data":  {
                 "stage":  "incomplete",
                 "tree":  {
                              "status":  "completed",
                              "root":  {
                                           "x":  -3,
                                           "y":  -60,
                                           "z":  89
                                       },
                              "blockName":  "birch_log",
                              "itemName":  "birch_log",
                              "height":  6,
                              "trunk":  [
                                            {
                                                "name":  "birch_log",
                                                "position":  {
                                                                 "x":  -3,
                                                                 "y":  -60,
                                                                 "z":  89
                                                             }
                                            },
                                            {
                                                "name":  "birch_log",
                                                "position":  {
                                                                 "x":  -3,
                                                                 "y":  -59,
                                                                 "z":  89
                                                             }
                                            },
                                            {
                                                "name":  "birch_log",
                                                "position":  {
                                                                 "x":  -3,
                                                                 "y":  -58,
                                                                 "z":  89
                                                             }
                                            },
                                            {
                                                "name":  "birch_log",
                                                "position":  {
                                                                 "x":  -3,
                                                                 "y":  -57,
                                                                 "z":  89
                                                             }
                                            },
                                            {
                                                "name":  "birch_log",
                                                "position":  {
                                                                 "x":  -3,
                                                                 "y":  -56,
                                                                 "z":  89
                                                             }
                                            },
                                            {
                                                "name":  "birch_log",
                                                "position":  {
                                                                 "x":  -3,
                                                                 "y":  -55,
                                                                 "z":  89
                                                             }
                                            }
                                        ],
                              "bounds":  {
                                             "min":  {
                                                         "x":  -3,
                                                         "y":  -60,
                                                         "z":  89
                                                     },
                                             "max":  {
                                                         "x":  -3,
                                                         "y":  -55,
                                                         "z":  89
                                                     }
                                         },
                              "ground":  {
                                             "name":  "dirt",
                                             "position":  {
                                                              "x":  -3,
                                                              "y":  -61,
                                                              "z":  89
                                                          }
                                         },
                              "hasLeaves":  true,
                              "shape":  "single_column",
                              "complete":  true,
                              "distance":  1.5028443142642725,
                              "scanned":  56,
                              "candidatesTruncated":  false,
                              "rejected":  [

                                           ],
                              "source":  "runtime_registry_loaded_column"
                          },
                 "item_name":  "birch_log",
                 "dimension":  "overworld",
                 "initial_count":  13,
                 "current_count":  0,
                 "mined":  [

                           ],
                 "scaffolds":  [

                               ],
                 "clear_budget":  64,
                 "cleared_blocks":  0,
                 "route_steps":  1,
                 "climbs":  0,
                 "climb_rounds":  0,
                 "tree_check":  null,
                 "failure":  "NO_SUPPORT"
             },
    "error":  {
                  "code":  "NO_SUPPORT",
                  "message":  "æ§è¡æªç¡®è®¤æææ»¡è¶³ï¼è¯·æçæ§è¡è®°å½ä¸æ¸¸æç°åºï¼ªèªå¨éè¯ã"
              },
    "verification":  null,
    "steps":  [
                  {
                      "request_id":  "4b092d4c17314d8998857a0fc7498870_1",
                      "tool":  "inspect_tree",
                      "arguments":  {
                                        "radius":  16,
                                        "max_height":  32
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "inspect_tree",
                                     "data":  {
                                                  "status":  "completed",
                                                  "root":  {
                                                               "x":  -3,
                                                               "y":  -60,
                                                               "z":  89
                                                           },
                                                  "blockName":  "birch_log",
                                                  "itemName":  "birch_log",
                                                  "height":  6,
                                                  "trunk":  [
                                                                {
                                                                    "name":  "birch_log",
                                                                    "position":  {
                                                                                     "x":  -3,
                                                                                     "y":  -60,
                                                                                     "z":  89
                                                                                 }
                                                                },
                                                                {
                                                                    "name":  "birch_log",
                                                                    "position":  {
                                                                                     "x":  -3,
                                                                                     "y":  -59,
                                                                                     "z":  89
                                                                                 }
                                                                },
                                                                {
                                                                    "name":  "birch_log",
                                                                    "position":  {
                                                                                     "x":  -3,
                                                                                     "y":  -58,
                                                                                     "z":  89
                                                                                 }
                                                                },
                                                                {
                                                                    "name":  "birch_log",
                                                                    "position":  {
                                                                                     "x":  -3,
                                                                                     "y":  -57,
                                                                                     "z":  89
                                                                                 }
                                                                },
                                                                {
                                                                    "name":  "birch_log",
                                                                    "position":  {
                                                                                     "x":  -3,
                                                                                     "y":  -56,
                                                                                     "z":  89
                                                                                 }
                                                                },
                                                                {
                                                                    "name":  "birch_log",
                                                                    "position":  {
                                                                                     "x":  -3,
                                                                                     "y":  -55,
                                                                                     "z":  89
                                                                                 }
                                                                }
                                                            ],
                                                  "bounds":  {
                                                                 "min":  {
                                                                             "x":  -3,
                                                                             "y":  -60,
                                                                             "z":  89
                                                                         },
                                                                 "max":  {
                                                                             "x":  -3,
                                                                             "y":  -55,
                                                                             "z":  89
                                                                         }
                                                             },
                                                  "ground":  {
                                                                 "name":  "dirt",
                                                                 "position":  {
                                                                                  "x":  -3,
                                                                                  "y":  -61,
                                                                                  "z":  89
                                                                              }
                                                             },
                                                  "hasLeaves":  true,
                                                  "shape":  "single_column",
                                                  "complete":  true,
                                                  "distance":  1.5028443142642725,
                                                  "scanned":  56,
                                                  "candidatesTruncated":  false,
                                                  "rejected":  [

                                                               ],
                                                  "source":  "runtime_registry_loaded_column"
                                              },
                                     "error":  null
                                 },
                      "before":  null,
                      "after":  null
                  },
                  {
                      "request_id":  "4b092d4c17314d8998857a0fc7498870_2",
                      "tool":  "inspect_mining_sources",
                      "arguments":  {
                                        "item_name":  "birch_log",
                                        "block_name":  "birch_log",
                                        "max_results":  16
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "inspect_mining_sources",
                                     "data":  {
                                                  "status":  "completed",
                                                  "item":  "birch_log",
                                                  "sources":  [
                                                                  {
                                                                      "name":  "birch_log"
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
                      "request_id":  "4b092d4c17314d8998857a0fc7498870_3",
                      "tool":  "excavate_region_batch",
                      "arguments":  {
                                        "bounds":  {
                                                       "min":  {
                                                                   "x":  -3,
                                                                   "y":  -60,
                                                                   "z":  89
                                                               },
                                                       "max":  {
                                                                   "x":  -3,
                                                                   "y":  -55,
                                                                   "z":  89
                                                               }
                                                   },
                                        "phase":  "enter",
                                        "entry_position":  {
                                                               "x":  -3,
                                                               "y":  -60,
                                                               "z":  89
                                                           },
                                        "max_blocks":  4,
                                        "max_steps":  16,
                                        "target_block":  "birch_log",
                                        "max_target_blocks":  6,
                                        "max_clear_blocks":  64,
                                        "max_place_blocks":  0
                                    },
                      "status":  "completed",
                      "result":  {
                                     "success":  true,
                                     "tool":  "excavate_region_batch",
                                     "data":  {
                                                  "status":  "completed",
                                                  "bounds":  {
                                                                 "min":  {
                                                                             "x":  -3,
                                                                             "y":  -60,
                                                                             "z":  89
                                                                         },
                                                                 "max":  {
                                                                             "x":  -3,
                                                                             "y":  -55,
                                                                             "z":  89
                                                                         }
                                                             },
                                                  "done":  false,
                                                  "remaining":  6,
                                                  "steps":  1,
                                                  "phase":  "enter",
                                                  "entryReached":  false,
                                                  "entryPosition":  {
                                                                        "x":  -3,
                                                                        "y":  -60,
                                                                        "z":  89
                                                                    },
                                                  "dugBlocks":  [

                                                                ],
                                                  "placedBlocks":  [

                                                                   ],
                                                  "position":  {
                                                                   "x":  -2.4996561365123293,
                                                                   "y":  -60,
                                                                   "z":  87.58289130579666
                                                               },
                                                  "error":  {
                                                                "code":  "NO_SUPPORT",
                                                                "message":  "çæ è
                                                                                 ä¸æ²¡æå¯é
                                                                                          ä¸æ ¼æ¯æã"
                                                            },
                                                  "completion_scope":  "excavation_batch",
                                                  "pickupVerified":  false,
                                                  "sequence":  {
                                                                   "pattern":  "front_slice_serpentine",
                                                                   "entrySide":  "north",
                                                                   "widthStart":  "min",
                                                                   "cursor":  0,
                                                                   "total":  6,
                                                                   "slices":  1,
                                                                   "nextTarget":  {
                                                                                      "x":  -3,
                                                                                      "y":  -55,
                                                                                      "z":  89
                                                                                  }
                                                               },
                                                  "targetHistory":  [

                                                                    ]
                                              },
                                     "error":  null
                                 },
                      "before":  {
                                     "timestamp":  1796196305136,
                                     "availability":  {
                                                          "player":  "available",
                                                          "inventory":  "available",
                                                          "nearbyEntities":  "available",
                                                          "nearbyBlocks":  "available"
                                                      },
                                     "player":  {
                                                    "position":  {
                                                                     "x":  -2.4996561365123293,
                                                                     "y":  -60,
                                                                     "z":  87.58289130579666
                                                                 },
                                                    "health":  20,
                                                    "food":  20,
                                                    "experienceLevel":  0,
                                                    "dimension":  "overworld",
                                                    "alive":  true,
                                                    "movement":  {
                                                                     "active":  false,
                                                                     "type":  null,
                                                                     "taskId":  null
                                                                 }
                                                },
                                     "inventory":  [
                                                       {
                                                           "name":  "raw_iron",
                                                           "count":  48,
                                                           "slot":  9
                                                       },
                                                       {
                                                           "name":  "diamond_pickaxe",
                                                           "count":  1,
                                                           "slot":  10
                                                       },
                                                       {
                                                           "name":  "spruce_log",
                                                           "count":  6,
                                                           "slot":  11
                                                       },
                                                       {
                                                           "name":  "cobblestone",
                                                           "count":  25,
                                                           "slot":  12
                                                       },
                                                       {
                                                           "name":  "spruce_sapling",
                                                           "count":  1,
                                                           "slot":  13
                                                       },
                                                       {
                                                           "name":  "netherite_axe",
                                                           "count":  1,
                                                           "slot":  36
                                                       },
                                                       {
                                                           "name":  "birch_log",
                                                           "count":  13,
                                                           "slot":  37
                                                       },
                                                       {
                                                           "name":  "cobblestone",
                                                           "count":  64,
                                                           "slot":  38
                                                       },
                                                       {
                                                           "name":  "cobblestone",
                                                           "count":  64,
                                                           "slot":  39
                                                       },
                                                       {
                                                           "name":  "dirt",
                                                           "count":  5,
                                                           "slot":  40
                                                       },
                                                       {
                                                           "name":  "cobblestone",
                                                           "count":  64,
                                                           "slot":  41
                                                       },
                                                       {
                                                           "name":  "cobblestone",
                                                           "count":  64,
                                                           "slot":  42
                                                       },
                                                       {
                                                           "name":  "cobblestone",
                                                           "count":  64,
                                                           "slot":  43
                                                       },
                                                       {
                                                           "name":  "cobblestone",
                                                           "count":  64,
                                                           "slot":  44
                                                       }
                                                   ]
                                 },
                      "after":  null
                  }
              ],
    "calls":  3,
    "created_at":  1796196304.8995037,
    "updated_at":  1796196305.1895657
}